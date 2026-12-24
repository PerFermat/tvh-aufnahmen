"""Wiederholung nach der Werbung: Manche Sender (z. B. HGTV, Pro7 MAXX) zeigen nach einem Werbeblock noch einmal,
was kurz davor lief. Gesucht wird, ob die ersten Minuten nach dem Block in den letzten Minuten davor schon
vorkamen – dann gehört das bis zum Ende der Wiederholung mit zum Block.

Vergleich über kleine Graubilder der Bildmitte (32×18, nur I-Bilder dekodiert, 2 je Sekunde): erst ein 576-Bit-Fingerabdruck
(Pixel heller als das Mittel), dann die mittlere Abweichung der normierten Bilder. Fast einfarbige Bilder
(Schwarzblende, Trennbild) zählen nicht; verlangt werden MIN_RUN aufeinanderfolgende gleiche Bilder – kurze
Senderjingles vor und nach der Werbung sind keine Wiederholung.

Läuft als eigener Schritt nach comskip (ads.py), ohne Abhängigkeiten auch direkt als Skript:
  repeats.py <Videodatei> <Ergebnis.json> [--sendung=<Beginn>:<Ende>] <Anfang>:<Ende> …"""
import json
import subprocess
import sys

FPS = 2          # Bilder je Sekunde (nur I-Bilder dekodiert, fps füllt auf)
W, H = 32, 18
# Nur die Bildmitte vergleichen: Senderlogo, Sendungstitel und Bauchbinden liegen am Rand und sind bei der
# Wiederholung oft anders (Breite, Höhe, links, oben als Anteil des Bildes)
CROP = (0.8, 0.6, 0.1, 0.18)
BEFORE = 300     # so weit vor dem Block suchen (s)
AFTER = 150      # so viel nach dem Block lesen (s)
START_MAX = 60   # die Wiederholung beginnt höchstens … s nach dem Block (danach etwa noch Trailer des Senders)
HASH_DIST = 40   # Vorauswahl: höchstens so viele der 576 Bits verschieden
MAD = 0.30       # Bestätigung: mittlere Abweichung der normierten Bilder
MIN_RUN = 16     # so viele gleiche Bilder mindestens (8 s)
MIN_SHARE = 0.7  # Anteil gleicher Bilder in der Wiederholung
GAP = 6          # so viele ungleiche Bilder hintereinander (3 s) beenden die Wiederholung
SKIP_START = 120  # Blöcke in den ersten … s immer auslassen (davor läuft noch die vorige Sendung)
MIN_BLOCK = 60   # kürzere Blöcke sind meist keine Werbepause


def fingerprint(px):
    """(Fingerabdruck, normiertes Bild) eines Graubilds – None, wenn es fast einfarbig ist."""
    n = len(px)
    m = sum(px) / n
    sd = (sum((p - m) ** 2 for p in px) / n) ** 0.5
    if sd < 12:
        return None
    h = 0
    for p in px:
        h = h << 1 | (p > m)
    return h, [(p - m) / sd for p in px]


def frames(fn, start, dur):
    cmd = ['ffmpeg', '-v', 'quiet', '-nostdin', '-skip_frame', 'nokey', '-ss', '%.2f' % max(0, start),
           '-t', '%.2f' % dur, '-i', fn, '-an', '-sn', '-vf', 'fps=%g,crop=iw*%g:ih*%g:iw*%g:ih*%g,scale=%d:%d:flags=area,format=gray' % (
               (FPS,) + CROP + (W, H)),
           '-f', 'rawvideo', '-']
    raw = subprocess.run(cmd, capture_output=True, timeout=900).stdout
    n = W * H
    return [fingerprint(raw[i:i + n]) for i in range(0, len(raw) - n + 1, n)]


def same(x, y):
    if x is None or y is None or bin(x[0] ^ y[0]).count('1') > HASH_DIST:
        return False
    return sum(abs(a - b) for a, b in zip(x[1], y[1])) / len(x[1]) <= MAD


def follow(before, after, i, j):
    """Von after[i] == before[j] aus der Wiederholung folgen. Kleine Aussetzer sind erlaubt: Die I-Bilder liegen vor
    und nach der Werbung nicht genau gleich (±1 Bild Versatz), an Szenenwechseln oder bei Einblendungen passen
    einzelne Bilder nicht. → (Länge bis zum letzten gleichen Bild, Anzahl gleicher Bilder)"""
    i0, last, miss, hits = i, i, 0, 0
    while i < len(after) and j < len(before):
        hit = next((d for d in (0, 1, -1) if 0 <= j + d < len(before) and same(after[i], before[j + d])), None)
        if hit is None:
            miss += 1
            if miss > GAP:
                break
        else:
            j += hit
            last, miss, hits = i, 0, hits + 1
        i, j = i + 1, j + 1
    return last - i0 + 1, hits


def best_run(before, after, start_max=START_MAX * FPS):
    """Längste Wiederholung after[i:i+k] ≈ before[j:j+k] mit i < start_max → (k, i, j)."""
    best = (0, 0, 0)
    for i in range(min(len(after), start_max)):
        if after[i] is None:
            continue
        for j in range(len(before)):
            if not same(after[i], before[j]) or (i and j and same(after[i - 1], before[j - 1])):
                continue  # nur am Anfang einer Folge beginnen
            k, hits = follow(before, after, i, j)
            if hits >= MIN_RUN and hits >= k * MIN_SHARE and k > best[0]:
                best = (k, i, j)
    return best


def check(fn, a, b, read=frames):
    """Neues Ende des Blocks a–b, wenn danach etwas von davor wiederholt wird – sonst None.
    → {'end': neues Ende, 'len': Länge der Wiederholung, 'at': Beginn nach dem Block}"""
    bs = max(0, a - BEFORE)
    k, i, _ = best_run(read(fn, bs, a - bs), read(fn, b, AFTER))
    if k < MIN_RUN:
        return None
    return {'end': round(b + (i + k) / FPS, 2), 'len': k / FPS, 'at': round(b + i / FPS, 2)}


def extend(fn, ads, read=frames, lo=0, hi=None):
    """Werbeblöcke mit Wiederholung danach verlängern → (Blöcke, [{'block': Nr., 'from': altes Ende, …}]).
    Nur Blöcke innerhalb der Sendung (lo–hi: ohne Vor- und Nachlauf) – davor und danach laufen andere Sendungen."""
    out, notes = [list(x) for x in ads], []
    for n, (a, b) in enumerate(out):
        if b - a < MIN_BLOCK or a < max(SKIP_START, lo) or (hi is not None and a >= hi):
            continue
        r = check(fn, a, b, read)
        if r:
            nxt = out[n + 1][0] if n + 1 < len(out) else None
            end = min(r['end'], nxt) if nxt is not None else r['end']
            out[n][1] = end
            notes.append(dict(r, block=n, end=end, **{'from': b}))
    return out, notes


def main(argv):
    fn, dst, rest = argv[0], argv[1], argv[2:]
    lo, hi = 0, None
    if rest and rest[0].startswith('--sendung='):  # Beginn:Ende der Sendung in der Datei (Ende darf fehlen)
        x, _, y = rest.pop(0)[10:].partition(':')
        lo, hi = float(x or 0), float(y) if y else None
    ads = [[float(x) for x in s.split(':')] for s in rest]
    ads, notes = extend(fn, ads, lo=lo, hi=hi)
    with open(dst, 'w') as f:
        json.dump({'ads': ads, 'repeats': notes}, f)


if __name__ == '__main__':
    main(sys.argv[1:])

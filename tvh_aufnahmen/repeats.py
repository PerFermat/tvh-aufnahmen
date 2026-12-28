"""Wiederholung nach der Werbung: Manche Sender (z. B. HGTV, Pro7 MAXX) zeigen nach einem Werbeblock noch einmal,
was kurz davor lief. Gesucht wird, ob die ersten Minuten nach dem Block in den letzten Minuten davor schon
vorkamen – dann gehört das bis zum Ende der Wiederholung mit zum Block.

Vergleich über kleine Graubilder der Bildmitte (32×18, nur I-Bilder dekodiert, 2 je Sekunde): erst ein 576-Bit-Fingerabdruck
(Pixel heller als das Mittel), dann die mittlere Abweichung der normierten Bilder. Fast einfarbige Bilder
(Schwarzblende, Trennbild) zählen nicht; verlangt werden MIN_RUN aufeinanderfolgende gleiche Bilder – kurze
Senderjingles vor und nach der Werbung sind keine Wiederholung.

Ähnliche Bilder allein genügen nicht: In einem Interview mit fester Kamera sieht vieles gleich aus. Darum muss an
beiden Stellen auch derselbe Ton zu hören sein (heard); er sagt zugleich genau, wie weit sie auseinanderliegen.

Geschnitten wird in der Mitte der Doppelung (check): erste Hälfte vor, zweite nach der Werbung.

Läuft als eigener Schritt nach comskip (ads.py), ohne Abhängigkeiten auch direkt als Skript:
  repeats.py <Videodatei> <Ergebnis.json> [--sendung=<Beginn>:<Ende>] <Anfang>:<Ende> …"""
import json
import subprocess
import sys

try:
    from .sound import BITS, STEP, ones, sound
except ImportError:  # als Skript gestartet
    from sound import BITS, STEP, ones, sound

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
ADJACENT = 15    # so viele Sekunden darf das Original vor dem vorigen Werbeblock enden (siehe extend)
FINE_FPS = 10    # Feinabstimmung der Schnittstelle: Bilder je Sekunde (alle dekodiert)
FINE_WIN = 6     # … so viele Sekunden um beide Stellen
FINE_MAX = 2     # … höchstens so viele Sekunden verschieben
FINE_MAD = 0.35  # … danach müssen beide Stellen so ähnlich sein, sonst bleibt der Block, wie er ist

SOUND_HALF = 8   # Ton: höchstens so viele Sekunden vor und nach der Schnittstelle vergleichen
SOUND_WIN = 10   # … und so weit um die zweite Stelle suchen (bei stehenden Bildern ist deren Lage ungenau)
SOUND_DIFF = 0.3  # … höchstens dieser Anteil der Bits verschieden (gemessen: Wiederholung bis 0,12, Fremdes ab 0,46)
SOUND_OFF = 0.15  # … ab dieser Abweichung (s) gilt die Lage nach dem Ton statt der nach dem Bild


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


def frames(fn, start, dur, fps=FPS, keys_only=True):
    cmd = ['ffmpeg', '-v', 'quiet', '-nostdin'] + (['-skip_frame', 'nokey'] if keys_only else []) + [
           '-ss', '%.2f' % max(0, start),
           '-t', '%.2f' % dur, '-i', fn, '-an', '-sn', '-vf', 'fps=%g,crop=iw*%g:ih*%g:iw*%g:ih*%g,scale=%d:%d:flags=area,format=gray' % (
               (fps,) + CROP + (W, H)),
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
    einzelne Bilder nicht. → (Länge bis zum letzten gleichen Bild, Anzahl gleicher Bilder, gleiche Paare (i, j))"""
    i0, last, miss, pairs = i, i, 0, []
    while i < len(after) and j < len(before):
        hit = next((d for d in (0, 1, -1) if 0 <= j + d < len(before) and same(after[i], before[j + d])), None)
        if hit is None:
            miss += 1
            if miss > GAP:
                break
        else:
            j += hit
            last, miss = i, 0
            pairs.append((i, j))
        i, j = i + 1, j + 1
    return last - i0 + 1, len(pairs), pairs


def best_run(before, after, start_max=START_MAX * FPS):
    """Längste Wiederholung after[i:i+k] ≈ before[j:j+k] mit i < start_max → (k, i, j, gleiche Paare)."""
    best = (0, 0, 0, [])
    for i in range(min(len(after), start_max)):
        if after[i] is None:
            continue
        for j in range(len(before)):
            if not same(after[i], before[j]) or (i and j and same(after[i - 1], before[j - 1])):
                continue  # nur am Anfang einer Folge beginnen
            k, hits, pairs = follow(before, after, i, j)
            if hits >= MIN_RUN and hits >= k * MIN_SHARE and k > best[0]:
                best = (k, i, j, pairs)
    return best


def diff(x, y):
    if x is None or y is None:
        return 2.0
    return sum(abs(p - q) for p, q in zip(x[1], y[1])) / len(x[1])


def refine(fn, s, e, read=frames):
    """Feinabstimmung: Die Suche liest nur I-Bilder, die Stellen s (Original) und e (Wiederholung) können darum um
    bis zu ~1 s versetzt sein. Hier je FINE_WIN s um beide Stellen mit FINE_FPS Bildern je Sekunde vollständig
    dekodieren und e so verschieben, dass an beiden Stellen dasselbe Bild steht. → (e, Abweichung) – die
    Abweichung ist None, wenn sich nichts vergleichen ließ."""
    w = FINE_WIN / 2
    a = read(fn, s - w, FINE_WIN, FINE_FPS, False)
    b = read(fn, e - w, FINE_WIN, FINE_FPS, False)
    if len(a) < FINE_FPS * 2 or len(b) < FINE_FPS * 2:
        return e, None
    best, shift = None, 0
    for d in range(-FINE_MAX * FINE_FPS, FINE_MAX * FINE_FPS + 1):
        pairs = [(a[k], b[k + d]) for k in range(len(a)) if 0 <= k + d < len(b)]
        if len(pairs) < FINE_FPS * 2:
            continue
        cost = sum(diff(x, y) for x, y in pairs) / len(pairs)
        if best is None or cost < best:
            best, shift = cost, d
    return round(e + shift / FINE_FPS, 2), best


def heard(fn, s, e, length):
    """Ist um s (Original) und e (Wiederholung) derselbe Ton zu hören? → (Anteil verschiedener Bits, Versatz von e in
    Sekunden) – None, wenn sich nichts vergleichen lässt (Stille, stehender Ton, keine Tonspur)."""
    h = min(SOUND_HALF, length / 2)
    a = sound(fn, s - h, 2 * h)
    b = sound(fn, e - h - SOUND_WIN, 2 * (h + SOUND_WIN))
    if len(a) < h / STEP or len(b) < len(a) or not 0.3 < sum(map(ones, a)) / len(a) / BITS < 0.7:
        return None
    n, d = min((sum(ones(x ^ y) for x, y in zip(a, b[d:])), d) for d in range(len(b) - len(a) + 1))
    begin = max(0, e - h - SOUND_WIN) + d * STEP  # so weit in der Datei liegt der Anfang von a noch einmal
    return n / len(a) / BITS, round(begin + h - e, 2)


def check(fn, a, b, read=frames):
    """Wird nach dem Block a–b etwas von davor wiederholt? Dann wird in der Mitte der Doppelung geschnitten: die
    erste Hälfte bleibt vor der Werbung, die zweite nach ihr – beide Stellen zeigen dasselbe Bild, der Übergang ist
    nahtlos, und die (oft ungenauen) Werbegrenzen liegen sicher im übersprungenen Teil. Sonst None.
    → {'start'/'end': neuer Block, 'len': Länge der Wiederholung, 'src': Beginn des Originals, 'at': … der Wiederholung}"""
    bs = max(0, a - BEFORE)
    k, i, j, pairs = best_run(read(fn, bs, a - bs), read(fn, b, AFTER))
    if k < MIN_RUN:
        return None
    im, jm = pairs[len(pairs) // 2]  # das mittlere gleiche Paar
    start = round(bs + jm / FPS, 2)
    end, cost = refine(fn, start, b + im / FPS, read)
    if cost is not None and cost > FINE_MAD:  # an den Schnittstellen nicht dasselbe Bild: lieber nichts ändern
        return None
    tone = heard(fn, start, end, k / FPS)
    if not tone or tone[0] > SOUND_DIFF:  # nur ähnliche Bilder, es wird etwas anderes gesprochen
        return None
    if abs(tone[1]) > SOUND_OFF:
        end = round(end + tone[1], 2)
    return {'start': start, 'end': end, 'len': k / FPS, 'sound': round(tone[0], 3),
            'src': round(bs + j / FPS, 2), 'at': round(b + i / FPS, 2)}


def extend(fn, ads, read=frames, lo=0, hi=None):
    """Werbeblöcke mit Wiederholung danach anpassen (siehe check) → (Blöcke, [{'block': Nr., 'from': [alter Block],
    'start', 'end', …}]). Nur Blöcke innerhalb der Sendung (lo–hi: ohne Vor- und Nachlauf) – davor und danach laufen
    andere Sendungen."""
    out, notes = [list(x) for x in ads], []
    for n, (a, b) in enumerate(out):
        if b - a < MIN_BLOCK or a < max(SKIP_START, lo) or (hi is not None and a >= hi):
            continue
        r = check(fn, a, b, read)
        if r and n and r['start'] < out[n - 1][1]:
            # Das Original lief vor dem vorigen Block: nur wenn es direkt an ihn anschließt, ist alles eine lange
            # Werbepause (mit einem für Sendung gehaltenen Stück dazwischen) – dann reicht der Block über beide
            # (überlappend). Liegt echte Sendung dazwischen, nichts ändern.
            if r['src'] + r['len'] < out[n - 1][0] - ADJACENT:
                continue
        if r:
            nxt = out[n + 1][0] if n + 1 < len(out) else None
            start = min(r['start'], a)
            end = max(min(r['end'], nxt) if nxt is not None else r['end'], b)
            out[n] = [start, end]
            notes.append(dict(r, block=n, start=start, end=end, **{'from': [a, b]}))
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

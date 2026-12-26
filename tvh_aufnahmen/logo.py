"""Senderlogo in den erkannten Werbeblöcken nachprüfen: Liegt ein weißes Logo auf hellem Himmel, sieht comskip es
nicht und hält die Stelle für Werbung. In echter Werbung fehlt das Logo dagegen durchgehend.

Das Logo wird aus der Aufnahme selbst gelernt: Kanten in den Bildecken, die in den meisten von REF über die Sendung
verteilten I-Bildern außerhalb der Blöcke gleich sind. Dann wird je Block an einigen I-Bildern gemessen, ob diese
Kanten da sind; ist das Logo über den Block verteilt zu sehen (false_alarm), war es keine Werbung. Ohne verlässliches Logo bleibt alles,
wie es ist.

Läuft als eigener Schritt nach comskip (ads.py), ohne Abhängigkeiten auch direkt als Skript:
  logo.py <Videodatei> <Ergebnis.json> <Dauer> <Anfang>:<Ende> …"""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

W, H = 640, 360
CW, CH = 184, 72    # Bildecke, in der das Logo gesucht wird
MARGIN = 6          # Bildrand auslassen (Rauschen, schwarze Säume)
REF = 36            # so viele Bilder zum Lernen des Logos
AWAY = 30           # … mit so viel Abstand zu den Blöcken (Grenzen sind ungenau)
EDGE = 0.35         # so beständig muss eine Kante sein (0–1)
MIN_MASK, MAX_MASK = 60, 4000  # so viele Kantenpunkte hat ein Logo
LINE = 0.5          # Zeilen/Spalten, die so weit durchlaufen, sind Bildränder (Balken), kein Logo
HIT = 0.4           # Logo erkannt: so viel der Kanten ist da
REF_HITS = 0.7      # verlässlich: in so vielen Lernbildern erkannt
SHARE = 0.35        # Block verwerfen: Logo in mindestens so vielen seiner Bilder (echte Werbung: 0 bis 0,12) …
SOFT = [min(1.0, abs(d) / 12) * (1 if d >= 0 else -1) for d in range(-255, 256)]  # Kantenstärke, begrenzt


def grab(fn, t):
    """Graubild (nächstes I-Bild) an der Stelle t oder None."""
    try:
        raw = subprocess.run(['ffmpeg', '-v', 'quiet', '-nostdin', '-threads', '1', '-skip_frame', 'nokey', '-ss',
                              '%.2f' % t, '-i', fn, '-an', '-sn', '-frames:v', '1', '-vf',
                              'yadif,scale=%d:%d,format=gray' % (W, H), '-f', 'rawvideo', '-'],
                             capture_output=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return raw if len(raw) == W * H else None


def corner(img, c):
    """Bildecke c (0–3: links/rechts oben, links/rechts unten) als Zeilen."""
    x = MARGIN if c % 2 == 0 else W - MARGIN - CW
    y = MARGIN if c < 2 else H - MARGIN - CH
    return [img[(y + r) * W + x:(y + r) * W + x + CW] for r in range(CH)]


def edges(rows):
    """Kantenstärke je Punkt, waagerecht und senkrecht (−1 … 1)."""
    gx, gy = [], []
    for r in range(1, CH - 1):
        a, b, c = rows[r - 1], rows[r], rows[r + 1]
        gx += [SOFT[255 + q - p] for p, q in zip(b, b[2:])]
        gy += [SOFT[255 + q - p] for p, q in zip(a[1:-1], c[1:-1])]
    return gx + gy


def learn(imgs):
    """Beständige Kanten in den vier Ecken: [(Ecke, {Punkt: Stärke})] – nur, wo es wie ein Logo aussieht."""
    out, w, n = [], CW - 2, (CW - 2) * (CH - 2)
    for c in range(4):
        cols = zip(*[edges(corner(i, c)) for i in imgs])
        mid = len(imgs) // 2
        mask = {k: m for k, m in ((k, sorted(v)[mid]) for k, v in enumerate(cols)) if abs(m) > EDGE}
        rows, columns = {}, {}
        for k in mask:
            y, x = divmod(k % n, w)
            rows[y] = rows.get(y, 0) + 1
            columns[x] = columns.get(x, 0) + 1
        mask = {k: m for k, m in mask.items() if rows[k % n // w] < 2 * LINE * w
                and columns[k % n % w] < 2 * LINE * (CH - 2)}
        if MIN_MASK <= len(mask) <= MAX_MASK:
            out.append((c, mask))
    return out


def seen(img, logos):
    """Ist eines der gelernten Logos im Bild?"""
    for c, mask in logos:
        e = edges(corner(img, c))
        if sum(e[k] * m for k, m in mask.items()) > HIT * sum(m * m for m in mask.values()):
            return True
    return False


def times(a, b):
    n = 8 if b - a < 100 else 12
    return [a + (b - a) * (k + 0.5) / n for k in range(n)]


def false_alarm(hits):
    """Logo oft genug und über den ganzen Block verteilt zu sehen: in beiden Hälften und in der Mitte. Nur am Anfang
    oder Ende (Abspann, dann Trailer; ungenaue Grenzen) bleibt es ein Werbeblock."""
    n = len(hits)
    return n > 0 and sum(hits) >= SHARE * n and any(hits[:n // 2]) and any(hits[n // 2:]) and any(hits[n // 4:n - n // 4])


def check(fn, duration, ads, read=grab):
    """→ (Blöcke ohne Fehlalarme, [{'start', 'end', 'share'}] der verworfenen, Anteil je Block oder None ohne Logo)"""
    free = [t for t in (duration * (k + 0.5) / 200 for k in range(200))
            if not any(a - AWAY < t < b + AWAY for a, b in ads)]
    ref = free if len(free) <= REF else [free[k * len(free) // REF] for k in range(REF)]
    with ThreadPoolExecutor(3) as pool:
        get = lambda ts: [x for x in pool.map(lambda t: read(fn, t), ts) if x]  # noqa: E731
        imgs = get(ref)
        if len(imgs) < REF // 2:
            return ads, [], None
        logos = [x for x in learn(imgs) if sum(seen(i, [x]) for i in imgs) >= REF_HITS * len(imgs)]
        if not logos:
            return ads, [], None
        found = [[seen(i, logos) for i in get(times(a, b))] for a, b in ads]
    shares = [round(sum(h) / len(h), 2) if h else 0 for h in found]
    return ([x for x, h in zip(ads, found) if not false_alarm(h)],
            [{'start': a, 'end': b, 'share': s} for (a, b), h, s in zip(ads, found, shares) if false_alarm(h)], shares)


def main(argv):
    fn, dst, duration = argv[0], argv[1], float(argv[2])
    ads, dropped, shares = check(fn, duration, [[float(x) for x in s.split(':')] for s in argv[3:]])
    with open(dst, 'w') as f:
        json.dump({'ads': ads, 'dropped': dropped, 'shares': shares}, f)


if __name__ == '__main__':
    main(sys.argv[1:])

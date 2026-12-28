"""Abdruck des Tons, um dieselbe Stelle wiederzuerkennen (learn.py, repeats.py): Tonhöhenbild aus ffmpeg
(showspectrumpic), je 32 ms 32 Bit – ob der Unterschied benachbarter Tonbänder gegenüber kurz davor steigt. Lautstärke
spielt damit keine Rolle. Ohne Abhängigkeiten zum Rest: repeats.py läuft als eigenes Skript."""
import subprocess

RATE, HOP, BINS = 8000, 256, 512
STEP = HOP / RATE  # Sekunden je Zeitpunkt
BITS = 32
EDGES = [int(round(300 * 10 ** (i / 33) * BINS / (RATE / 2))) for i in range(34)]  # 33 Bänder, 300–3000 Hz
SMOOTH, LAG = 8, 4  # Zeilen zum Mitteln, Abstand der verglichenen Zeilen


def sound(fn, start, dur):
    """Abdruck des Tons ab start (Liste von 32-Bit-Zahlen, eine je STEP)."""
    pcm = subprocess.run(
        ['nice', '-n', '19', 'ffmpeg', '-v', 'quiet', '-nostdin', '-ss', '%.3f' % max(0, start), '-t', '%.3f' % (dur + 1),
         '-i', fn, '-map', '0:a:0', '-ac', '1', '-ar', str(RATE), '-f', 's16le', '-'],
        capture_output=True, timeout=300).stdout
    return prints(spectrum(pcm))[:int(dur / STEP)]


def spectrum(pcm):
    """Tonhöhenbild, je STEP eine Zeile mit BINS Werten. Die überlappenden Fenster liegen hier schon hintereinander:
    ffmpeg überlappt sie je nach Version verschieden (5.1 gar nicht, dann passte kaum etwas zusammen)."""
    size = 4 * BINS  # Bytes je Fenster (2 × BINS Werte zu 16 Bit)
    n = (len(pcm) - size) // (2 * HOP) + 1
    if n < 1:
        return b''
    return subprocess.run(
        ['nice', '-n', '19', 'ffmpeg', '-v', 'quiet', '-f', 's16le', '-ar', str(RATE), '-ac', '1', '-i', '-',
         '-filter_complex', 'showspectrumpic=s=%dx%d:legend=0:orientation=horizontal:mode=combined:'
         'color=intensity:scale=log:win_func=hann,format=gray' % (BINS, n), '-frames:v', '1', '-f', 'rawvideo', '-'],
        input=b''.join(pcm[i * 2 * HOP:i * 2 * HOP + size] for i in range(n)), capture_output=True, timeout=300).stdout


def prints(raw):
    """Zahlen aus dem Tonhöhenbild, über SMOOTH Zeilen gemittelt – sonst hinge zu viel davon ab, wie die Tonfolge
    zufällig im 32-ms-Raster liegt."""
    rows = []
    for i in range(0, len(raw) - BINS + 1, BINS):
        row = raw[i:i + BINS]
        e = [sum(row[a:b]) / (b - a) for a, b in zip(EDGES, EDGES[1:])]
        rows.append([y - x for x, y in zip(e, e[1:])])
    if len(rows) < SMOOTH + LAG:
        return []
    total = [sum(c) for c in zip(*rows[:SMOOTH])]
    sums = [total]
    for old, new in zip(rows, rows[SMOOTH:]):
        total = [t - o + x for t, o, x in zip(total, old, new)]
        sums.append(total)
    out = []
    for p, q in zip(sums, sums[LAG:]):
        h = 0
        for x, y in zip(p, q):
            h = h << 1 | (y > x + 1e-6)
        out.append(h)
    return out


def ones(x):
    return bin(x).count('1')

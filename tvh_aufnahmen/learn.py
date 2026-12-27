"""Aus den eigenen Schnittmarken lernen, je Sender: Wo der Nutzer Beginn, Ende und Werbung selbst setzt, steht meist
dieselbe Tonfolge des Senders (Jingle vor der Sendung, Trenner vor der Werbung). Von jeder gespeicherten Marke bleibt
ein Abdruck des Tons (±SIDE s) und der Abstand zur automatisch erkannten Stelle. Stimmen MIN_SAME Marken überein, wird
die Tonfolge in anderen Aufnahmen des Senders rund um die erkannte Stelle gesucht und die Grenze dorthin gelegt. Ohne
Treffer bleibt alles, wie es ist – außer die Erkennung liegt in mehreren Aufnahmen gleich weit daneben (shift).

Abdruck: Tonhöhenbild aus ffmpeg (showspectrumpic), je 32 ms 32 Bit – ob der Unterschied benachbarter Tonbänder
gegenüber kurz davor steigt. Lautstärke spielt damit keine Rolle. Dieselbe Tonfolge weicht um höchstens etwa 10 %
der Bits ab, Fremdes um rund 40 %.

Das Ergebnis steht im Resultat der Werbesuche (ads.py) unter „learned“, die erkannten Blöcke bleiben daneben erhalten.
Das Ende der Sendung wird gemerkt, aber noch nicht gesucht."""
import json
import os
import statistics
import subprocess
import threading
import time

from . import idle
from .files import file_exists
from .tvh import entry_info

FILE = os.path.expanduser('~/.cache/tvh-aufnahmen/gelernt.json')
RATE, HOP, BINS = 8000, 256, 512
STEP = HOP / RATE  # Sekunden je Zeitpunkt
BITS = 32
EDGES = [int(round(300 * 10 ** (i / 33) * BINS / (RATE / 2))) for i in range(34)]  # 33 Bänder, 300–3000 Hz
SMOOTH, LAG = 8, 4  # Zeilen zum Mitteln, Abstand der verglichenen Zeilen
SIDE = 8         # so viele Sekunden vor und nach der Marke
LEN = 62         # Länge einer Tonfolge in Zeitpunkten (2 s)
MAX_DIFF = int(0.25 * LEN * BITS)
SLACK = 22       # so viele Zeitpunkte (0,7 s) darf die Lage zur Marke schwanken
MIN_SAME = 3     # so viele Marken müssen übereinstimmen
MAX_SHIFT = 240  # weiter weg von der erkannten Stelle wird nie gesucht (s)
MARGIN = 15      # Suchbereich: gelernte Abstände ± so viele Sekunden
SPREAD = 3       # fester Versatz: die Abstände schwanken höchstens so viel (s)
KEEP = 24        # so viele Marken je Sender und Art auswerten (die neuesten)
KINDS = ('start', 'end', 'ad', 'adend')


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


def packs(p):
    """Je Zeitpunkt die LEN folgenden Werte als eine große Zahl – so ist ein Vergleich ein XOR."""
    mask, w, out = (1 << BITS * LEN) - 1, 0, []
    for i, x in enumerate(p):
        w = (w << BITS | x) & mask
        if i >= LEN - 1:
            out.append(w)
    return out


def ones(x):
    return bin(x).count('1')


def dull(w):
    """Stille oder ein stehender Ton – passt sonst zu jeder anderen Stille."""
    return not 0.3 < ones(w) / (LEN * BITS) < 0.7


def find_sounds(entries):
    """Tonfolgen, die bei mindestens MIN_SAME Marken an derselben Stelle liegen → [(Tonfolge, Lage), …]; Lage =
    Zeitpunkte vom Anfang der Tonfolge bis zur Marke."""
    packed, left, out = [packs(e) for e in entries], set(range(len(entries))), []
    mark = int(SIDE / STEP)
    while len(left) >= MIN_SAME and len(out) < 3:
        best = (0, 0, None, None, None)
        for a in sorted(left):
            for i in range(0, len(packed[a]), LEN // 4):
                w = packed[a][i]
                if dull(w):
                    continue
                hits, total = {a}, 0
                for b in left - {a}:
                    near = packed[b][max(0, i - SLACK):i + SLACK + 1]
                    d = min((ones(w ^ x) for x in near), default=MAX_DIFF + 1)
                    if d <= MAX_DIFF:
                        hits.add(b)
                        total += d
                if (len(hits), -total) > best[:2] or best[2] is None:
                    best = (len(hits), -total, w, mark - i, hits)
        if best[0] < MIN_SAME:
            break
        out.append((best[2], best[3]))
        left -= best[4]
    return out


def make_rule(items):
    """Was sich aus den Marken einer Art lernen lässt. items: [{uuid, delta, sound}], neueste zuletzt."""
    items = items[-KEEP:]
    deltas = [x['delta'] for x in items if x['delta'] is not None and abs(x['delta']) <= MAX_SHIFT]
    if len(items) < MIN_SAME:
        return None
    rule = {'sounds': find_sounds([x['sound'] for x in items]), 'shift': 0,
            'from': min(deltas, default=0) - MARGIN, 'to': max(deltas, default=0) + MARGIN,
            'mid': statistics.median(deltas) if deltas else 0}
    if len(deltas) >= MIN_SAME and max(deltas) - min(deltas) <= SPREAD and abs(rule['mid']) >= 1.5 and \
            len({x['uuid'] for x in items if x['delta'] is not None}) > 1:
        rule['shift'] = rule['mid']
    return rule if rule['sounds'] or rule['shift'] else None


def locate(rule, p, begin, expect, last=False):
    """Stelle (s) der gelernten Tonfolge im Abdruck p, der bei begin anfängt: die nächste an expect, mit last die
    letzte. None ohne Treffer."""
    hits = []
    for w, lead in rule['sounds']:
        found = [(ones(w ^ x), i) for i, x in enumerate(packs(p))]
        for d, i in found:
            if d <= MAX_DIFF and d == min(y for y, _j in found[max(0, i - LEN):i + LEN]):
                hits.append(begin + (i + lead) * STEP)
    if not hits:
        return None
    return max(hits) if last else min(hits, key=lambda t: abs(t - expect))


def matching(ads, a, b):
    """Nummer des erkannten Blocks, der den Block a–b am meisten überdeckt, oder None."""
    best = max(((min(b, y) - max(a, x), n) for n, (x, y) in enumerate(ads)), default=(0, None))
    return best[1] if best[0] > 0 else None


class Learn:
    def __init__(self, app, path=FILE, start=True):
        self.app, self.path = app, path
        self.lock = threading.Lock()
        self.wake = threading.Condition(self.lock)
        self.queue, self.now, self.rules = [], None, {}
        try:
            with open(path) as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault('marks', {})    # Aufnahme → {channel, items: [{kind, delta, sound}]}
        self.data.setdefault('ignore', [])   # Aufnahmen, deren Marken nach „Gelerntes löschen“ nicht wieder zählen
        if start:
            threading.Thread(target=self.worker, daemon=True).start()

    def save(self):
        with open(self.path + '.tmp', 'w') as f:
            json.dump(self.data, f)
        os.replace(self.path + '.tmp', self.path)

    def put(self, job, front=False):
        with self.lock:
            self.queue = [q for q in self.queue if q[:2] != job[:2]]
            self.queue.insert(0 if front else len(self.queue), job)
            self.wake.notify_all()

    def note(self, uuid, marks):
        """Der Nutzer hat Marken gespeichert – gleich merken, vielleicht wird danach geschnitten."""
        with self.lock:
            if uuid in self.data['ignore']:
                self.data['ignore'].remove(uuid)
        self.put(('learn', uuid, marks), True)

    def scanned(self, uuid):
        """Werbesuche fertig: Gelerntes anwenden."""
        self.put(('apply', uuid))

    def wait(self, uuid, timeout=60):
        """Vor dem Ersetzen der Datei: warten, bis ihre Marken gemerkt sind."""
        end = time.time() + timeout
        with self.lock:
            while time.time() < end and any(q and q[:2] == ('learn', uuid) for q in self.queue + [self.now]):
                self.wake.wait(1)

    def forget(self, uuid=None):
        """Marken einer Aufnahme (vom Nutzer gelöscht) oder alles Gelernte vergessen."""
        with self.lock:
            if uuid:
                self.queue = [q for q in self.queue if q[:2] != ('learn', uuid)]
                if self.data['marks'].pop(uuid, None) is None:
                    return
            else:
                self.queue = []
                self.data = {'marks': {}, 'ignore': sorted(self.app.cfg.get('marks') or {})}
            self.rules = {}
            self.save()
        if not uuid:
            for u, r in list(self.app.ads.results.items()):
                if r.get('learned'):
                    self.app.ads.set_learned(u, None)

    def rule(self, channel):
        """Gelernte Regeln eines Senders ({Art: Regel}), beim ersten Mal berechnet."""
        if channel not in self.rules:
            with self.lock:
                items = [dict(x, uuid=u) for u, m in self.data['marks'].items() if m['channel'] == channel
                         for x in m['items']]
            got = {k: make_rule([x for x in items if x['kind'] == k]) for k in KINDS}
            self.rules[channel] = {k: r for k, r in got.items() if r}
        return self.rules[channel]

    def info(self):
        """Für die Einstellungen: je Sender die Zahl gemerkter Marken."""
        out = {}
        with self.lock:
            for m in self.data['marks'].values():
                out[m['channel']] = out.get(m['channel'], 0) + len(m['items'])
        return out

    # ---------- Hintergrund ----------
    def worker(self):
        time.sleep(20)
        try:
            self.catch_up()
        except (OSError, ValueError) as x:
            print('Lernen: %s' % x, flush=True)
        while True:
            with self.lock:
                while not self.queue:
                    self.wake.wait()
                kind = self.queue[0][0]
            # Merken geht auch neben einer Wiedergabe (wenige kurze Lesestellen), Suchen nur im Leerlauf
            why = idle.busy(self.app.tvh)
            if why in ('rec', 'tvh') or why and kind == 'apply':
                time.sleep(5)
                continue
            with self.lock:
                if not self.queue:
                    continue
                job = self.now = self.queue.pop(0)
            try:
                self.learn(*job[1:]) if job[0] == 'learn' else self.apply(job[1])
            except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as x:
                print('Lernen %s: %s' % (job[1], x), flush=True)
            finally:
                with self.lock:
                    self.now = None
                    self.wake.notify_all()

    def catch_up(self):
        """Nach dem Start: noch nicht gemerkte Marken und noch nicht nachgesehene Aufnahmen."""
        for u, m in (self.app.cfg.get('marks') or {}).items():
            if u not in self.data['marks'] and u not in self.data['ignore']:
                self.put(('learn', u, m))
        there = {e['uuid'] for e in self.app.tvh.entries()}
        for u, r in list(self.app.ads.results.items()):
            if u in there and 'learned' not in r and r.get('ads') and not r.get('cut'):
                self.scanned(u)

    def detected(self, uuid, e):
        """(erkannte Blöcke, Nummern der an Wiederholungen ausgerichteten, erkannter Beginn, Ende) – ohne Gelerntes."""
        from .ads import probe
        from .marks import padding_marks
        r = self.app.ads.results.get(uuid) or {}
        dur = r.get('duration') or probe(e['filename'])[0]
        pad = padding_marks(e, dur)
        sig = self.app.programme.raw(uuid, e['filename']) or {}
        pick = lambda k: sig[k] if sig.get(k) is not None else pad[k]  # noqa: E731
        return ([] if r.get('cut') else r.get('ads') or [], {x.get('block') for x in r.get('repeats') or []},
                pick('start'), pick('end'))

    def learn(self, uuid, marks):
        e = entry_info(self.app.tvh, uuid)
        fn, channel = e.get('filename'), e.get('channelname')
        if not file_exists(fn) or not channel:
            return
        ads, exact, start, end = self.detected(uuid, e)
        want = [(k, marks[k], d) for k, d in (('start', start), ('end', end)) if marks.get(k) is not None]
        for a, b in marks.get('ads') or []:
            n = matching(ads, a, b)
            if n in exact and n is not None:
                continue  # in der Mitte einer Wiederholung geschnitten – mitten in der Sendung
            want += [('ad', a, ads[n][0] if n is not None else None), ('adend', b, ads[n][1] if n is not None else None)]
        items = []
        for kind, t, was in want:
            p = sound(fn, t - SIDE, 2 * SIDE) if t >= SIDE else []
            if len(p) >= 2 * SIDE / STEP - 3:  # am Dateirand unvollständig
                items.append({'kind': kind, 'delta': None if was is None else round(t - was, 2), 'sound': p})
        with self.lock:
            self.data['marks'].pop(uuid, None)
            if items:
                self.data['marks'][uuid] = {'channel': channel, 'items': items}
            self.rules.pop(channel, None)
            self.save()
        if self.rule(channel):
            for x in self.app.tvh.entries():
                r = self.app.ads.results.get(x['uuid'])
                if x.get('channelname') == channel and r and not r.get('cut'):
                    self.scanned(x['uuid'])

    def apply(self, uuid):
        r = self.app.ads.results.get(uuid)
        if not r or r.get('cut'):
            return
        e = entry_info(self.app.tvh, uuid)
        if not file_exists(e.get('filename')):
            return
        rules = self.rule(e.get('channelname'))
        ads, exact, start, end = self.detected(uuid, e)
        out, moved = [list(x) for x in ads], []

        def look(kind, t):
            rule = rules.get(kind)
            if not rule or t is None:
                return None
            got = None
            if rule['sounds']:
                while idle.busy(self.app.tvh):
                    time.sleep(5)
                a = max(0, t + rule['from'] - SIDE)
                p = sound(e['filename'], a, t + rule['to'] + SIDE - a)
                got = locate(rule, p, a, t + rule['mid'], kind == 'adend')
            return got if got is not None else t + rule['shift'] if rule['shift'] else None
        for n, (a, b) in enumerate(ads):
            if n in exact or start is not None and b < start or end is not None and a > end:
                continue
            x, y = look('ad', a), look('adend', b)
            x, y = round(a if x is None else x, 2), round(b if y is None else y, 2)
            if y - x >= 10 and (n == 0 or x > out[n - 1][1]) and (n + 1 == len(ads) or y < ads[n + 1][0]) and [x, y] != [a, b]:
                out[n] = [x, y]
                moved.append(n)
        t = look('start', start)
        self.app.ads.set_learned(uuid, {'ads': out, 'moved': moved, 'start': None if t is None else round(t, 2)}
                                 if moved or t is not None else {})

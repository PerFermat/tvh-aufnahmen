"""Standbilder für den Schnittmarken-Dialog: Zwischenspeicher und Vorausberechnung.

Je Position braucht der Dialog vier Bilder – das Bild vor dem Schnitt-I-Bild, das I-Bild selbst und klein das
I-Bild davor bzw. danach. Nach jeder Anzeige werden die Bilder für die möglichen Knöpfe vorausberechnet: zuerst
der zuletzt benutzte Knopf in seiner Richtung, dann die Sprünge nach Größe (I-Bild, 1 s, 5 s, …), jeweils zuerst in
der Richtung der letzten Eingabe. Jede neue Anzeige ersetzt die Warteschlange (neu priorisiert).
Vorausberechnet wird nur mit I-Bild-Verzeichnis (keyindex) und nicht, während geschnitten oder aufgenommen wird.

Die Vorschau auf der Zeitleiste des Players (preview) nutzt denselben Zwischenspeicher, ohne Vorausberechnung."""
import bisect
import collections
import os
import subprocess
import tempfile
import threading

from . import keyindex

CACHE_MAX = 600          # Bilder im Speicher (je ~20–40 KB)
STEPS = ('k', 1, 5, 15, 30, 60, 120, 240)  # Knöpfe im Dialog: I-Bild und Sprünge in Sekunden
THREADS = 2
SCALE = 'yadif,scale=640:trunc(320/dar)*2,setsar=1'  # im Seitenverhältnis der Anzeige (SD hat keine quadratischen Pixel)


# Bilderbogen (▦): kleine Bilder, mehrere je ffmpeg-Aufruf – allein dessen Start kostet auf dem Raspberry 0,15 s
SHEET_SCALE = 'yadif,scale=400:trunc(200/dar)*2:flags=fast_bilinear,setsar=1'
SHEET_ROW = 7            # so viele Bilder je Aufruf vorausberechnen (eine Zeile)
SHEET_SIDE = 17          # Bilder links und rechts der Mitte (5 Zeilen)


def finer(step):
    """Abstand des Bilderbogens: eine Stufe kleiner als die letzte Sprungtaste, sonst 30 s (wie mkFiner im Browser)."""
    return 30 if step is None else STEPS[max(0, STEPS.index(step) - 1)]


def parse_last(last):
    """Letzte Knopf-Eingabe des Dialogs: „k+“/„k-“ (I-Bild) oder Sekunden mit Vorzeichen → (Schritt, Richtung)."""
    s = str(last or '').strip()
    if s in ('k+', 'k-'):
        return 'k', 1 if s == 'k+' else -1
    try:
        v = float(s)
    except ValueError:
        return None, 1
    step = int(abs(v)) if abs(v) in STEPS else None
    return step, -1 if v < 0 else 1


def order_steps(last):
    """Reihenfolge der Vorausberechnung: der zuletzt benutzte Knopf zuerst, dann nach Größe, jeweils zuerst in der
    Richtung der letzten Eingabe."""
    step, d = parse_last(last)
    out = [(step, d)] if step else []
    for s in STEPS:
        for dd in (d, -d):
            if (s, dd) not in out:
                out.append((s, dd))
    return out


def around(keys, t):
    i = bisect.bisect_right(keys, t + 0.02)
    return (keys[i - 1] if i else None), (keys[i] if i < len(keys) else None)


def snap_target(keys, frm, step):
    """Wohin ein Sprung um step Sekunden von frm aus landet – dieselbe Regel wie mkSnap im Browser: das nächst-
    gelegene I-Bild; landet es wieder am Ausgangspunkt, das nächste in Sprungrichtung."""
    t = max(0.0, round(frm + step, 2))
    prev, nxt = around(keys, t)
    prev = t if prev is None else prev
    nxt = t if nxt is None else nxt
    s = nxt if nxt > t and nxt - t < t - prev else prev
    if step > 0 and s <= frm + 0.01 and nxt > frm + 0.01:
        s = nxt
    if step < 0 and s >= frm - 0.01:
        s = prev
    return s


def key_step(keys, frm, d):
    """„± I-Bild“: das nächste bzw. vorherige I-Bild."""
    if d > 0:
        i = bisect.bisect_right(keys, frm + 0.02)
        return keys[i] if i < len(keys) else None
    i = bisect.bisect_left(keys, frm - 0.02)
    return keys[i - 1] if i else None


def targets(keys, t, last):
    """Ziel-Positionen (I-Bilder) der Knöpfe in der Reihenfolge der Vorausberechnung, ohne Doppelte."""
    out = []
    for s, d in order_steps(last):
        k = key_step(keys, t, d) if s == 'k' else snap_target(keys, t, d * s)
        if k is not None and abs(k - t) > 0.005 and k not in out:
            out.append(k)
    return out


def images_for(keys, k):
    """Die vier Bilder einer Position k (I-Bild): Bild davor, k selbst, I-Bild davor und danach (Bild im Bild)."""
    i = bisect.bisect_left(keys, k - 0.02)
    before = keys[i - 1] if i else None
    j = bisect.bisect_right(keys, k + 0.02)
    after = keys[j] if j < len(keys) else None
    out = [(k, True), (k, False)]
    out += [(x, False) for x in (before, after) if x is not None]
    return out


def render(fn, t, before, keys=None, nice=0, near=False):
    """Standbild als JPEG (640 Pixel breit). before: das letzte Bild vor t – dekodiert ab dem I-Bild davor (aus dem
    Verzeichnis), sonst ab einer halben Sekunde vorher. Ein I-Bild selbst ohne die Bilder davor zu dekodieren;
    near: ein I-Bild in der Nähe genügt."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, 'f.jpg')
        if before and t > 0.05:
            s = None
            if keys:
                i = bisect.bisect_left(keys, t - 0.02)
                s = keys[i - 1] if i and t - keys[i - 1] < 5 else None
            s = max(0.0, t - 0.5) if s is None else s
            cmd = ['ffmpeg', '-v', 'error', '-y', '-ss', '%.3f' % s, '-i', fn, '-t', '%.3f' % (t - s - 0.001),
                   '-vf', SCALE, '-q:v', '4', '-update', '1', out]
        else:
            iframe = near or bool(keys) and any(abs(k - t) < 0.006 for k in keyindex.window(keys, t, 0.05))
            cmd = ['ffmpeg', '-v', 'error', '-y'] + (['-skip_frame', 'nokey'] if iframe else []) + [
                '-ss', '%.3f' % max(0.0, t), '-i', fn, '-frames:v', '1', '-vf', SCALE, '-q:v', '4', out]
        if nice:
            cmd = ['nice', '-n', str(nice)] + cmd
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode or not os.path.isfile(out) or not os.path.getsize(out):
            return None
        with open(out, 'rb') as f:
            return f.read()


def render_sheet(fn, times, nice=0):
    """Mehrere I-Bilder klein in einem Aufruf; je Zeit ein JPEG oder None."""
    with tempfile.TemporaryDirectory() as d:
        cmd = (['nice', '-n', str(nice)] if nice else []) + ['ffmpeg', '-v', 'error', '-y', '-nostdin']
        for t in times:
            cmd += ['-threads', '1', '-probesize', '1500000', '-analyzeduration', '0', '-skip_frame', 'nokey',
                    '-ss', '%.3f' % max(0.0, t), '-i', fn]
        for i in range(len(times)):
            cmd += ['-map', '%d:v:0' % i, '-frames:v', '1', '-vf', SHEET_SCALE, '-q:v', '4', '-update', '1',
                    os.path.join(d, '%d.jpg' % i)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
        out = []
        for i in range(len(times)):
            try:
                with open(os.path.join(d, '%d.jpg' % i), 'rb') as f:
                    out.append(f.read() or None)
            except OSError:
                out.append(None)
        return out


class Frames:
    def __init__(self, app, threads=THREADS, start=True):
        self.app = app
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.cache = collections.OrderedDict()  # (Datei, Stempel, t, before) → JPEG
        self.jobs = []        # [(Datei, t, before)] – Vorausberechnung, vorne zuerst; t als Tupel: Zeile des Bilderbogens
        self.doing = set()    # Bilder des Bogens, die gerade entstehen
        self.req = None       # neueste Anzeige (Datei, t, letzte Eingabe) – wird zur Warteschlange
        self.gen = 0          # steigt mit jeder Anzeige: ältere Pläne verfallen
        if start:
            for _i in range(threads):
                threading.Thread(target=self.worker, daemon=True).start()

    @staticmethod
    def key(fn, t, before):
        try:
            st = tuple(keyindex.stamp(fn))
        except OSError:
            st = None
        return fn, st, round(float(t), 2), bool(before)

    def cached(self, k):
        with self.lock:
            data = self.cache.get(k)
            if data is not None:
                self.cache.move_to_end(k)
            return data

    def put(self, k, data):
        with self.lock:
            self.cache[k] = data
            self.cache.move_to_end(k)
            while len(self.cache) > CACHE_MAX:
                self.cache.popitem(last=False)

    def get(self, fn, t, before=False):
        """Bild für den Dialog: aus dem Zwischenspeicher, sonst sofort erzeugen (Vorrang vor der Vorausberechnung)."""
        k = self.key(fn, t, before)
        data = self.cached(k)
        if data is None:
            keys = keyindex.INDEX.load(fn) if keyindex.INDEX else None
            data = render(fn, float(t), before, keys)
            if data:
                self.put(k, data)
        return data

    def preview(self, fn, t):
        """Vorschau für die Zeitleiste: das I-Bild an der Stelle – schnell, weil nur dieses eine dekodiert wird."""
        keys = keyindex.INDEX.load(fn) if keyindex.INDEX else None
        at = around(keys, float(t))[0] if keys else None
        at = float(t) if at is None else at
        k = self.key(fn, at, False)
        data = self.cached(k)
        if data is None:
            data = render(fn, at, False, keys, near=True)
            if data and keys:  # ohne Verzeichnis ist es nicht genau das Bild bei t – nicht für den Dialog merken
                self.put(k, data)
        return data

    def sheet(self, fn, times, nice=0):
        """Kleine Bilder für den Bilderbogen (je Zeit JPEG oder None). Was gerade schon entsteht, wird abgewartet."""
        ks = [self.key(fn, t, False)[:3] + ('klein',) for t in times]
        with self.cv:
            mine = [(k, t) for k, t in zip(ks, times) if k not in self.cache and k not in self.doing]
            self.doing.update(k for k, _t in mine)
        try:
            if mine:
                imgs = render_sheet(fn, [t for _k, t in mine], nice)
                for (k, t), data in zip(mine, imgs):
                    data = data or self.get(fn, t)  # einzeln noch einmal
                    if data:
                        self.put(k, data)
        finally:
            with self.cv:
                self.doing.difference_update(k for k, _t in mine)
                self.cv.notify_all()
        with self.cv:
            self.cv.wait_for(lambda: not self.doing.intersection(ks), timeout=30)
        return [self.cached(k) for k in ks]

    def plan(self, fn, t, last):
        """Neue Anzeige im Dialog: Vorausberechnung neu priorisieren (die alte Warteschlange verfällt)."""
        with self.cv:
            self.gen += 1
            self.req = (fn, float(t), last, self.gen)
            self.jobs = []
            self.cv.notify_all()

    def drop(self):
        """Vorausberechnung verwerfen – jetzt werden andere Bilder gebraucht (Bilderbogen)."""
        with self.cv:
            self.gen += 1
            self.req, self.jobs = None, []

    def busy(self):
        """Nicht vorausberechnen, während geschnitten oder aufgenommen wird (Plattenlast)."""
        cutter = getattr(self.app, 'cutter', None)
        if not cutter:
            return False
        if cutter.running or any(p['state'] == 'running' for p in cutter.prep.values()):
            return True
        try:
            return cutter.idle_reason() == 'rec'
        except OSError:
            return True

    def expand(self, req):
        fn, t, last, _gen = req
        keys = keyindex.INDEX.load(fn) if keyindex.INDEX else None
        if not keys or self.busy():
            return []
        jobs, seen = [], set()
        for n, k in enumerate(targets(keys, t, last)):
            if n == 2:  # nach den Zielen der letzten Taste: der Bilderbogen, Zeile für Zeile von der Mitte aus
                jobs += self.sheet_jobs(fn, keys, t, last)
            for x, before in images_for(keys, k):
                key = self.key(fn, x, before)
                if key not in seen and self.cached(key) is None:
                    seen.add(key)
                    jobs.append((fn, x, before))
        return jobs

    def sheet_jobs(self, fn, keys, t, last):
        from .marks import strip_times
        step = finer(parse_last(last)[0])
        ts = strip_times(keys, t, 0 if step == 'k' else step, SHEET_SIDE)
        rows = [[x for x in ts[i:i + SHEET_ROW] if x is not None] for i in range(0, len(ts), SHEET_ROW)]
        mid = len(rows) // 2
        return [(fn, tuple(r), False) for r in sorted(rows, key=lambda r: abs(rows.index(r) - mid)) if r]

    def worker(self):
        while True:
            with self.cv:
                while not self.jobs and not self.req:
                    self.cv.wait()
                req, self.req = self.req, None
                job = None if req else self.jobs.pop(0)
            if req:
                jobs = self.expand(req)
                with self.cv:
                    if self.gen == req[3] and not self.req:  # inzwischen keine neuere Anzeige
                        self.jobs = jobs
                        self.cv.notify_all()
                continue
            fn, t, before = job
            if isinstance(t, tuple):
                self.sheet(fn, t, nice=10)
                continue
            k = self.key(fn, t, before)
            if self.cached(k) is not None:
                continue
            keys = keyindex.INDEX.load(fn) if keyindex.INDEX else None
            data = render(fn, t, before, keys, nice=10)
            if data:
                self.put(k, data)  # auch nach einer neuen Anzeige nützlich (z. B. beim Zurückspringen)

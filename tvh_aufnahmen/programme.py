"""Beginn und Ende der Sendung aus dem Sendersignal: Der Sender schickt im Datenstrom ständig mit, welche Sendung
gerade läuft (EIT present/following, PID 0x12) – TVHeadend zeichnet das mit auf. Wo die laufende Sendung wechselt,
beginnt bzw. endet die Aufnahme inhaltlich. ZDF, 3sat, arte und die Dritten schalten bildgenau um, viele Privatsender
nur nach Plan (dann ist es nicht besser als Vor-/Nachlauf, aber auch nicht schlechter).

Gelesen werden nur wenige Stellen der Datei: SAMPLES Stichproben, dann Halbieren bis zum Wechsel. In mit ffmpeg
geschnittenen Dateien fehlt das Signal – dann gilt weiter der Vor-/Nachlauf (marks.padding_marks).

Die Ergebnisse liegen in einem Zwischenspeicher; fehlende werden im Leerlauf nachgeholt (Programme.worker)."""
import json
import os
import threading
import time

from . import idle
from .files import file_exists

FILE = os.path.expanduser('~/.cache/tvh-aufnahmen/sendersignal.json')
PACKET = 188
CHUNK = PACKET * 3000
READ_MAX = 10 << 20    # so weit nach dem nächsten Signal suchen (kommt mindestens alle 2 s)
SAMPLES = 24           # Stichproben über die Datei
EXACT = 500000         # so genau (Bytes, unter 1 s) den Wechsel suchen
START_TOL = 1200       # so viele Sekunden darf der Beginn laut Signal vom EPG abweichen (Verspätung)
CHECK = 900            # Sekunden zwischen zwei Durchgängen im Hintergrund


def packets(d, pid):
    """Stellen der Pakete mit dieser PID im Block d (beginnt auf einer Paketgrenze)."""
    hi, lo, sync = d[1::PACKET], d[2::PACKET], d[0::PACKET]
    i = lo.find(pid & 255)
    while i >= 0:
        if sync[i] == 0x47 and hi[i] & 31 == pid >> 8 and (i + 1) * PACKET <= len(d):
            yield i * PACKET
        i = lo.find(pid & 255, i + 1)


def payload(d, i):
    o = i + 4 + (d[i + 4] + 1 if d[i + 3] & 0x20 else 0)
    return d[o:i + PACKET] if d[i + 3] & 0x10 else b''


def pcr_before(d, i):
    """Uhrzeit des Datenstroms (s) am letzten Paket mit PCR bis zur Stelle i – sonst am ersten danach."""
    for r in (range(i, -1, -PACKET), range(i, len(d) - PACKET + 1, PACKET)):
        for k in r:
            if d[k] == 0x47 and d[k + 3] & 0x20 and d[k + 4] >= 7 and d[k + 5] & 0x10:
                return (d[k + 6] << 25 | d[k + 7] << 17 | d[k + 8] << 9 | d[k + 9] << 1 | d[k + 10] >> 7) / 90000
    return None


def service_id(fn):
    """Kennung des Senders in der Datei (erstes Programm der PAT; TVHeadend schreibt sie meist auf 1 um)."""
    with open(fn, 'rb') as f:
        d = f.read(CHUNK * 4)
    for i in packets(d, 0):
        p = payload(d, i)
        if not d[i + 1] & 0x40 or not p:
            continue
        s = p[1 + p[0]:]
        for k in range(8, min(len(s) - 4, ((s[1] & 15) << 8 | s[2]) - 1) if len(s) > 12 else 0, 4):
            if s[k] << 8 | s[k + 1]:
                return s[k] << 8 | s[k + 1]
    return None


def bcd(b):
    return (b >> 4) * 10 + (b & 15)


def running(section, sid):
    """(Nummer, Beginn laut Signal) der laufenden Sendung aus einem EIT-Abschnitt – None, wenn er zu einem anderen
    Sender gehört oder keine Sendung enthält."""
    s = section
    if len(s) < 30 or s[0] != 0x4e or s[6] != 0 or s[3] << 8 | s[4] != sid or s[16:21] == b'\xff' * 5:
        return None
    day = (s[16] << 8 | s[17]) - 40587  # MJD → Tage seit 1970
    return s[14] << 8 | s[15], day * 86400 + bcd(s[18]) * 3600 + bcd(s[19]) * 60 + bcd(s[20])


def look(fn, off, sid):
    """Die ab dieser Stelle laufende Sendung: (PCR, Nummer, Beginn) oder None."""
    buf = None
    with open(fn, 'rb') as f:
        f.seek(off // PACKET * PACKET)
        for _n in range(READ_MAX // CHUNK + 1):
            d = f.read(CHUNK)
            for i in packets(d, 0x12):
                p = payload(d, i)
                if not p:
                    continue
                if not d[i + 1] & 0x40:
                    if buf is not None:
                        buf += p
                    continue
                done = buf + p[1:1 + p[0]] if buf is not None else b''
                buf = p[1 + p[0]:]
                while len(done) >= 3 and done[0] != 0xff:
                    n = ((done[1] & 15) << 8 | done[2]) + 3
                    if len(done) < n:
                        break
                    r = running(done[:n], sid)
                    if r:
                        t = pcr_before(d, i)
                        if t is not None:
                            return (t,) + r
                    done = done[n:]
            if len(d) < CHUNK:
                return None
    return None


def find(fn, start, duration, check=None):
    """Die Sendung mit Beginn start (laut EPG) in der Datei: {'start', 'end'} in Sekunden ab Dateianfang. start ist
    None, wenn sie schon am Dateianfang läuft, end ist None, wenn sie bis zum Dateiende läuft. Ohne (brauchbares)
    Signal None. check(): zwischendurch aufgerufen, darf warten."""
    size, sid = os.path.getsize(fn), service_id(fn)
    if not sid or not duration:
        return None
    zero = look(fn, 0, sid)
    if not zero:
        return None

    def at(off):
        if check:
            check()
        x = look(fn, off, sid)
        return x and ((x[0] - zero[0]) % (2 ** 33 / 90000), x[1], x[2])  # der Zähler läuft nach 26,5 h über
    offs = [size * k // SAMPLES for k in range(SAMPLES)] + [max(0, size - READ_MAX)]
    pts = [(o, x) for o, x in ((o, at(o)) for o in sorted(offs)) if x]
    near = [(abs(x[2] - start), x[1]) for _o, x in pts if abs(x[2] - start) <= START_TOL]
    if not near:
        return None
    ev = min(near)[1]
    hits = [k for k, (_o, x) in enumerate(pts) if x[1] == ev]

    def change(k, into):
        """Wechsel zwischen Stichprobe k und k + 1: zur Sendung hin (into) oder von ihr weg."""
        lo, (hi, b) = pts[k][0], pts[k + 1]
        while hi - lo > EXACT:
            m = (lo + hi) // 2
            x = at(m)
            if not x:
                return None
            if (x[1] == ev) == into:
                hi, b = m, x
            else:
                lo = m
        # Zeitsprung im Datenstrom (Störung): Zeit und Stelle in der Datei passen nicht zusammen
        return round(b[0], 2) if abs(b[0] - hi / size * duration) < max(120, duration * 0.15) else None
    a = change(hits[0] - 1, True) if hits[0] else None
    z = change(hits[-1], False) if hits[-1] + 1 < len(pts) else None
    if (hits[0] and a is None) or (hits[-1] + 1 < len(pts) and z is None):
        return None
    return {'start': a, 'end': z}


class Programme:
    def __init__(self, app, path=FILE):
        self.app = app
        self.path = path
        self.lock = threading.Lock()
        try:
            with open(path) as f:
                self.known = json.load(f)
        except (OSError, ValueError):
            self.known = {}

    def start(self):
        threading.Thread(target=self.worker, daemon=True).start()

    def cached(self, uuid, fn):
        """Wie raw, der Beginn aber aus eigenen Marken gelernt (learn.py), falls gefunden – dann mit exact."""
        r = self.raw(uuid, fn)
        ads = getattr(self.app, 'ads', None)
        t = ((ads.results.get(uuid) or {}).get('learned') or {}).get('start') if ads and r else None
        return dict(r, start=t, exact=True) if t is not None else r

    def raw(self, uuid, fn):
        """Gespeichertes Ergebnis ({'start', 'end'}, None ohne Signal) – False, wenn die Datei noch nicht (oder in
        einer anderen Fassung) untersucht ist."""
        r = self.known.get(uuid)
        try:
            return r['signal'] if r and r['size'] == os.path.getsize(fn) else False
        except OSError:
            return False

    def get(self, uuid, e, duration, check=None):
        """Wie cached, untersucht die Datei aber bei Bedarf gleich (wenige Sekunden)."""
        fn = e.get('filename')
        r = self.cached(uuid, fn)
        if r is not False or e.get('sched_status') == 'recording':  # läuft noch: Datei wächst
            return r or None
        try:
            size = os.path.getsize(fn)
            r = find(fn, int(e.get('start') or 0), duration, check)
        except (OSError, IndexError):
            return None
        with self.lock:
            self.known[uuid] = {'size': size, 'signal': r}
            self.save()
        return r

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + '.tmp', 'w') as f:
            json.dump(self.known, f)
        os.replace(self.path + '.tmp', self.path)

    def hold(self):
        while idle.busy(self.app.tvh):
            time.sleep(idle.CHECK)

    def sweep(self):
        """Alle fertigen Aufnahmen ohne Ergebnis untersuchen, gelöschte vergessen."""
        from .ads import probe
        entries = self.app.tvh.call('dvr/entry/grid_finished', limit=100000).get('entries', [])
        uuids = {e['uuid'] for e in entries}
        with self.lock:
            for u in [u for u in self.known if u not in uuids]:
                del self.known[u]
        if getattr(self.app, 'previews', None):
            self.app.previews.clean(uuids)
        for e in entries:
            if file_exists(e.get('filename')) and self.cached(e['uuid'], e['filename']) is False:
                self.hold()
                self.get(e['uuid'], e, probe(e['filename'])[0], self.pause)

    def pause(self):
        """Zwischen zwei Lesestellen: höchstens alle paar Sekunden nachfragen, ob noch Leerlauf ist."""
        if time.time() - getattr(self, 'asked', 0) > 5:
            self.hold()
            self.asked = time.time()

    def worker(self):
        time.sleep(60)  # nach dem Start erst alles andere
        while True:
            try:
                self.sweep()
            except (OSError, ValueError, KeyError) as x:
                print('Sendersignal: %s' % x, flush=True)
            time.sleep(CHECK)

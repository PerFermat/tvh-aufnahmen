"""Werbung erkennen mit comskip (Debian-Paket „comskip“).

Die Hintergrundaufgabe nimmt sich jede Minute höchstens eine fertige Aufnahme vor – mit niedrigster Priorität
(nice/ionice), immer nur eine zugleich. Automatisch werden nur Aufnahmen der letzten AUTO_DAYS Tage untersucht,
ältere auf Wunsch. Ergebnis je Aufnahme: Werbeblöcke in Sekunden ab Dateianfang und die Dateilänge. Die Aufnahmen
selbst bleiben unverändert; comskip schreibt nur in den Cache-Ordner. Hat eine Aufnahme Schnittmarken (marks.py),
gelten nur diese.

Gespeichert werden die Blöcke so, wie comskip sie findet. Der Zeitversatz aus den Einstellungen (Beginn und Ende
je eigens, in Sekunden) wird erst bei der Ausgabe angewendet – so wirkt eine Änderung sofort auf alle Aufnahmen.
Er gleicht aus, dass Sender ihr Logo oft schon ein paar Sekunden vor der Werbung ausblenden und danach eine
Programmvorschau mit Logo zeigen, die comskip zur Sendung zählt. Betriebsart: auto (neue Aufnahmen von selbst),
manual (nur auf Wunsch) oder off (keine Erkennung, keine Anzeige)."""
import json
import os
import shutil
import subprocess
import threading
import time

from .i18n import _
from .tvh import entry_info

DIR = os.path.expanduser('~/.cache/tvh-aufnahmen/werbung')
AUTO_DAYS = 30  # Standard: so viele Tage zurück automatisch untersuchen (einstellbar, ads_days)
IDLE_CHECK = 900  # nichts zu tun: erst nach so vielen Sekunden wieder nach neuen Aufnahmen sehen …
IDLE_CHECK_EVENTS = 3600  # … bzw. so selten, wenn TVHeadend Änderungen an Aufnahmen selbst meldet (tvh_events)
MODES = ('auto', 'manual', 'off')
MAX_SHIFT = 120  # Sekunden Zeitversatz höchstens
INI = """detect_method=111
verbose=0
output_edl=1
output_txt=0
output_default=0
output_framearray=0
live_tv=0
thread_count=4
"""


def probe(path):
    """Länge der Datei, Versatz des ersten Videobilds gegenüber dem Dateianfang (Sekunden) und der Zeitstempel
    des Dateianfangs (für marks.keyframes)."""
    try:
        out = subprocess.run(['ffprobe', '-v', 'quiet', '-print_format', 'json', '-show_entries',
                              'format=start_time,duration:stream=codec_type,start_time', path],
                             capture_output=True, text=True, timeout=120).stdout
        d = json.loads(out or '{}')
        start = float(d.get('format', {}).get('start_time') or 0)
        video = next((float(s['start_time']) for s in d.get('streams', [])
                      if s.get('codec_type') == 'video' and s.get('start_time')), start)
        return float(d.get('format', {}).get('duration') or 0), max(0.0, video - start), start
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0, 0.0, 0.0


def shifted(ads, duration, start, end):
    """Werbeblöcke mit Zeitversatz. Ein Block ab Dateianfang bzw. bis Dateiende bleibt dort verankert."""
    out = []
    for a, b in ads:
        a2 = a if a <= 1 else max(0.0, a + start)
        b2 = b if duration and b >= duration - 1 else (min(duration, b + end) if duration else b + end)
        if b2 - a2 > 1:
            out.append([round(a2, 2), round(b2, 2)])
    return out


def read_edl(path):
    """comskip-EDL: je Zeile „Anfang Ende 0“ in Sekunden."""
    blocks = []
    try:
        with open(path) as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    a, b = float(parts[0]), float(parts[1])
                    if b > a:
                        blocks.append([round(a, 2), round(b, 2)])
    except (OSError, ValueError):
        pass
    return blocks


class Ads:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.proc = None  # (uuid, Popen, Arbeitsordner, Dateiname, auf Wunsch?)
        self.wanted = []  # auf Wunsch vorgezogene Aufnahmen (übersteht einen Neustart, siehe save_wanted)
        self.current = None  # die gewünschte, die comskip gerade untersucht – bleibt bis zum Ergebnis in wanted.json
        os.makedirs(DIR, exist_ok=True)
        with open(os.path.join(DIR, 'comskip.ini'), 'w') as f:
            f.write(INI)
        try:
            with open(os.path.join(DIR, 'wanted.json')) as f:
                self.wanted = json.load(f)
        except (OSError, ValueError):
            pass
        self.idle_since = 0  # wann die automatische Suche zuletzt nichts mehr zu tun fand
        self.pending = None  # so viele Aufnahmen warten noch auf die automatische Untersuchung (None = unbekannt)
        self.results = {}
        for name in os.listdir(DIR):
            if name.endswith('.json') and name != 'wanted.json':
                try:
                    with open(os.path.join(DIR, name)) as f:
                        self.results[name[:-5]] = json.load(f)
                except (OSError, ValueError):
                    pass

    def save_wanted(self):
        """Warteschlange sichern – samt der gerade untersuchten: Wird der Dienst mittendrin neu gestartet (Update),
        bricht comskip ab, und sie kommt nach dem Start als erste wieder dran."""
        with open(os.path.join(DIR, 'wanted.json'), 'w') as f:
            json.dump(([self.current] if self.current else []) + self.wanted, f)

    @staticmethod
    def available():
        return bool(shutil.which('comskip'))

    def settings(self):
        cfg = self.app.cfg
        mode = cfg.get('ads_mode') if cfg.get('ads_mode') in MODES else ('auto' if cfg.get('ads', True) else 'manual')
        days = cfg.get('ads_days')
        return {'mode': mode, 'start': float(cfg.get('ads_start') or 0), 'end': float(cfg.get('ads_end') or 0),
                'days': int(days) if days is not None else AUTO_DAYS}

    def blocks(self, r):
        s = self.settings()
        return shifted(r.get('ads', []), r.get('duration', 0), s['start'], s['end'])

    def summary(self):
        """Für die Oberfläche: je Aufnahme Werbeblöcke (mit Zeitversatz), dazu was gerade läuft und was wartet.
        Bei „off“ bleibt die Liste leer – dann zeigt die Oberfläche nichts zur Werbung."""
        s = self.settings()
        with self.lock:
            running = self.proc[0] if self.proc else None
            return dict(s, comskip=self.available(), available=self.available() and s['mode'] != 'off',
                        running=running, wanted=list(self.wanted), pending=self.pending,
                        results={} if s['mode'] == 'off' else
                        {u: {'ads': self.blocks(r), 'error': r.get('error'), 'cut': r.get('cut')}
                                  for u, r in self.results.items()})

    def active(self):
        """Für die Status-Seite: die gerade untersuchte Aufnahme ({uuid, since, wanted}) oder None."""
        with self.lock:
            if not self.proc or self.proc[1].poll() is not None:
                return None
            # danach noch automatisch zu untersuchen (pending zählt die laufende automatische mit); die auf Wunsch
            # eingereihten zeigt der Status einzeln (server.active_jobs)
            auto = max(0, (self.pending or 0) - (0 if self.proc[4] else 1))
            return {'uuid': self.proc[0], 'since': int(getattr(self, 'started', 0)), 'wanted': self.proc[4],
                    'pending': self.pending, 'more': auto}

    def configure(self, req):
        mode = req.get('mode')
        if mode not in MODES:
            raise ValueError(_('srv.bad_mode'))
        try:
            start, end = float(req.get('start') or 0), float(req.get('end') or 0)
        except (TypeError, ValueError):
            raise ValueError(_('srv.ads_shift', n=MAX_SHIFT))
        if abs(start) > MAX_SHIFT or abs(end) > MAX_SHIFT:
            raise ValueError(_('srv.ads_shift', n=MAX_SHIFT))
        days = max(1, min(365, int(req.get('days') if req.get('days') is not None else self.settings()['days'])))
        self.app.change(ads_mode=mode, ads_start=start, ads_end=end, ads_days=days)
        self.idle_since = 0  # mit den neuen Einstellungen gleich wieder nachsehen
        if mode == 'off':
            self.stop()
        return self.summary()

    def stop(self):
        with self.lock:
            if self.proc:
                self.proc[1].terminate()
                self.proc = None
            self.current = None

    def forget(self, uuid):
        """Ergebnis und ausstehende Suche einer Aufnahme verwerfen (die Datei wurde geschnitten)."""
        with self.lock:
            self.results.pop(uuid, None)
            if uuid in self.wanted:
                self.wanted.remove(uuid)
                self.save_wanted()
        try:
            os.remove(os.path.join(DIR, uuid + '.json'))
        except OSError:
            pass

    def cut_done(self, uuid, duration):
        """Geschnittene Aufnahme: gilt als untersucht, ohne Werbung – die automatische Suche lässt sie aus."""
        res = {'at': int(time.time()), 'duration': duration, 'offset': 0, 'ads': [], 'cut': True}
        with open(os.path.join(DIR, uuid + '.json'), 'w') as f:
            json.dump(res, f)
        with self.lock:
            self.results[uuid] = res

    def request(self, uuid):
        if self.settings()['mode'] == 'off':
            raise ValueError(_('srv.ads_off'))
        with self.lock:
            self.results.pop(uuid, None)
            try:
                os.remove(os.path.join(DIR, uuid + '.json'))
            except OSError:
                pass
            if uuid not in self.wanted and not (self.proc and self.proc[0] == uuid and self.proc[4]):
                self.wanted.append(uuid)
                self.save_wanted()
            self.idle_since = 0
        return self.summary()

    def step(self):
        """Läuft comskip, nur nachsehen; sonst die nächste Aufnahme beginnen. Wartet eine gewünschte Aufnahme,
        wird eine automatische Untersuchung abgebrochen – sie kommt später von vorn wieder dran."""
        if not self.available() or self.settings()['mode'] == 'off':
            return
        with self.lock:
            if self.proc:
                uuid, p, work, fn, wanted = self.proc
                if p.poll() is None:
                    if not (self.wanted and not wanted):
                        return
                    p.terminate()
                    p.wait(timeout=30)
                    self.proc, uuid = None, None
                else:
                    self.proc = None
            else:
                uuid = None
        if uuid:
            self.finish(uuid, p.returncode, work, fn)
            return
        # Nichts mehr zu tun gewesen und nichts gewünscht: nicht jede Minute die ganze Aufnahmeliste holen
        events = getattr(self.app, 'events', None)
        pause = IDLE_CHECK_EVENTS if events and events.alive else IDLE_CHECK
        if not self.wanted and self.idle_since and time.time() - self.idle_since < pause:
            return
        uuid, fn, wanted = self.next()
        if not uuid:
            self.idle_since = time.time()
            return
        self.idle_since = 0
        work = os.path.join(DIR, 'arbeit')
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        cmd = ['nice', '-n', '19', 'ionice', '-c', '3', 'comskip', '--ini=' + os.path.join(DIR, 'comskip.ini'),
               '--output=' + work, fn]
        with self.lock:
            with open(os.path.join(work, 'comskip.log'), 'w') as log:  # Grund, falls comskip scheitert
                self.proc = (uuid, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT), work, fn, wanted)
            self.started = time.time()

    def next(self):
        entries = self.app.tvh.call('dvr/entry/grid_finished', limit=100000).get('entries', [])
        by_uuid = {e['uuid']: e for e in entries}
        with self.lock:
            wanted = list(self.wanted)
        for u in wanted:
            if u not in by_uuid:
                # Nicht unter den fertigen – etwa ein beim Schneiden mit neuer Länge neu angelegter Eintrag, den
                # TVHeadend anders einordnet. Auf Wunsch trotzdem untersuchen: den Eintrag direkt laden.
                try:
                    by_uuid[u] = entry_info(self.app.tvh, u)
                except (OSError, ValueError, KeyError, IndexError):  # Eintrag weg
                    pass
        with self.lock:
            while self.wanted:
                u = self.wanted.pop(0)
                e = by_uuid.get(u)
                ok = e and os.path.isfile(e.get('filename') or '')
                if not ok:
                    err = (_('srv.ads_no_entry', u=u) if not e else
                           _('srv.ads_no_file', f=e.get('filename') or '?'))
                    print('Werbesuche: %s' % err, flush=True)
                    self.results[u] = {'at': int(time.time()), 'ads': [], 'error': err}
                self.current = u if ok else None
                self.save_wanted()
                if ok:
                    return u, e['filename'], True
            done = set(self.results)
        if self.settings()['mode'] != 'auto':
            self.pending = None
            return None, None, False
        since = time.time() - self.settings()['days'] * 86400
        todo = [e for e in sorted(entries, key=lambda e: -(e.get('start') or 0))
                if e['uuid'] not in done and (e.get('start') or 0) >= since and os.path.isfile(e.get('filename') or '')]
        self.pending = len(todo)
        if todo:
            return todo[0]['uuid'], todo[0]['filename'], False
        return None, None, False

    def finish(self, uuid, code, work, fn):
        edl = (next((os.path.join(work, n) for n in os.listdir(work) if n.endswith('.edl')), None)
               if os.path.isdir(work) else None)
        duration, offset = probe(fn)[:2]
        ads = read_edl(edl) if edl else []
        res = {'at': int(time.time()), 'duration': duration, 'offset': offset, 'ads': ads}
        if code not in (0, 1) and not edl:  # comskip endet mit 1, wenn es keine Werbung findet
            res['error'] = 'comskip %s' % code
            try:
                with open(os.path.join(work, 'comskip.log'), errors='replace') as f:
                    tail = [x.strip() for x in f.read().splitlines() if x.strip()][-3:]
            except OSError:
                tail = []
            if tail:
                res['error'] += ': ' + ' / '.join(tail)[:300]
            print('Werbesuche %s: %s' % (fn, res['error']), flush=True)
        with open(os.path.join(DIR, uuid + '.json'), 'w') as f:
            json.dump(res, f)
        shutil.rmtree(work, ignore_errors=True)
        from . import keyindex  # zusammen mit der Werbesuche: I-Bild-Verzeichnis für den Schnittmarken-Dialog
        keyindex.build_async(fn)
        with self.lock:
            self.results[uuid] = res
            if self.current == uuid:
                self.current = None
                self.save_wanted()

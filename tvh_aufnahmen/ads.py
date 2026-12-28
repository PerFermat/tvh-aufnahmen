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
import re
import shutil
import subprocess
import sys
import threading
import time

from . import idle, logo, repeats
from .i18n import _
from .tvh import entry_info

DIR = os.path.expanduser('~/.cache/tvh-aufnahmen/werbung')
AUTO_DAYS = 30  # Standard: so viele Tage zurück automatisch untersuchen (einstellbar, ads_days)
IDLE_CHECK = 900  # nichts zu tun: erst nach so vielen Sekunden wieder nach neuen Aufnahmen sehen …
IDLE_CHECK_EVENTS = 3600  # … bzw. so selten, wenn TVHeadend Änderungen an Aufnahmen selbst meldet (tvh_events)
MODES = ('auto', 'manual', 'off')
MAX_SHIFT = 120  # Sekunden Zeitversatz höchstens
MAX_GAP = 600  # Sekunden Mindestabstand höchstens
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


def comskip_cmd(fn, work):
    return ['nice', '-n', '19', 'ionice', '-c', '3', 'comskip', '--ini=' + os.path.join(DIR, 'comskip.ini'),
            '--output=' + work, fn]


def log_percent(path, offset=0):
    """Fortschritt von comskip in Prozent: die letzte Angabe „…, 57%“ im Log (ab offset – frühere Läufe zählen
    nicht) oder None."""
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(offset, f.tell() - 600))
            tail = f.read().decode('utf-8', 'replace')
    except OSError:
        return None
    m = re.findall(r'(\d{1,3})%', tail)
    return min(100, int(m[-1])) if m else None


def remaining(elapsed, pct):
    """Geschätzte Restzeit in Sekunden aus der bisherigen Dauer und dem Fortschritt (erst ab 2 %, vorher zu
    ungenau) oder None."""
    if pct is None or pct < 2 or elapsed <= 0:
        return None
    return int(elapsed * (100 - min(pct, 100)) / pct)


def crashed(code):
    """comskip durch ein Signal beendet (z. B. -11 = Speicherzugriffsfehler) – nicht „keine Werbung“ (1)."""
    return code is not None and (code < 0 or code >= 128)


def find_edl(work):
    if not os.path.isdir(work):
        return None
    return next((os.path.join(work, n) for n in sorted(os.listdir(work)) if n.endswith('.edl')), None)


def fallback_audio(fn):
    """Index der ersten Tonspur, die nicht AC3/E-AC3 ist (darüber stürzt comskip ab), sonst None = nur Bild."""
    try:
        out = subprocess.run(['ffprobe', '-v', 'quiet', '-print_format', 'json', '-show_entries',
                              'stream=index,codec_type,codec_name', fn],
                             capture_output=True, text=True, timeout=120).stdout
        streams = json.loads(out or '{}').get('streams', [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return next((st['index'] for st in streams if st.get('codec_type') == 'audio'
                 and st.get('codec_name') not in ('ac3', 'eac3')), None)


def merged(ads, gap):
    """Werbeblöcke mit weniger als gap Sekunden dazwischen zusammenfassen – etwa eine kurze Programmvorschau mit
    Senderlogo mitten in der Werbung, die comskip für die Sendung hält."""
    out = []
    for a, b in sorted(ads):
        if out and a - out[-1][1] < gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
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
        self.proc = None  # (uuid, Popen, Arbeitsordner, Dateiname, auf Wunsch?, Stufe: None/'remux'/'retry')
        self.wanted = []  # auf Wunsch vorgezogene Aufnahmen (übersteht einen Neustart, siehe save_wanted)
        self.current = None  # die gewünschte, die comskip gerade untersucht – bleibt bis zum Ergebnis in wanted.json
        self.paused = None  # (Grund, seit) – comskip angehalten, weil aufgenommen oder abgespielt wird (idle.py)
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
                'gap': float(cfg.get('ads_gap') or 0), 'days': int(days) if days is not None else AUTO_DAYS}

    def blocks(self, r):
        s = self.settings()
        # An einer Wiederholung ausgerichtete Blöcke (repeats.py) sitzen schon genau – verschoben liefe etwas doppelt
        exact = {x.get('block') for x in r.get('repeats') or []}
        own = r.get('learned') or {}  # aus den eigenen Marken gelernte Grenzen (learn.py)
        exact |= set(own.get('moved') or [])
        out = []
        for n, block in enumerate(own.get('ads') or r.get('ads', [])):
            out += shifted([block], r.get('duration', 0), *((0, 0) if n in exact else (s['start'], s['end'])))
        return merged(out, s['gap'])

    def summary(self):
        """Für die Oberfläche: je Aufnahme Werbeblöcke (mit Zeitversatz), dazu was gerade läuft und was wartet.
        Bei „off“ bleibt die Liste leer – dann zeigt die Oberfläche nichts zur Werbung."""
        s = self.settings()
        with self.lock:
            running = self.proc[0] if self.proc else None
            return dict(s, learned=self.app.learn.info() if getattr(self.app, 'learn', None) else {}, previews=bool(self.app.cfg.get('previews', True)), comskip=self.available(), available=self.available() and s['mode'] != 'off',
                        running=running, wanted=list(self.wanted), pending=self.pending,
                        results={} if s['mode'] == 'off' else
                        {u: {'ads': self.blocks(r), 'error': r.get('error'), 'cut': r.get('cut'),
                                      'duration': r.get('duration'), 'repeats': r.get('repeats') or []}
                                  for u, r in self.results.items()})

    def active(self):
        """Für die Status-Seite: die gerade untersuchte Aufnahme ({uuid, since, wanted}) oder None."""
        with self.lock:
            if not self.proc or self.proc[1].poll() is not None:
                return None
            # danach noch automatisch zu untersuchen (pending zählt die laufende automatische mit); die auf Wunsch
            # eingereihten zeigt der Status einzeln (server.active_jobs)
            auto = max(0, (self.pending or 0) - (0 if self.proc[4] else 1))
            out = {'uuid': self.proc[0], 'since': int(getattr(self, 'started', 0)), 'wanted': self.proc[4],
                   'pending': self.pending, 'more': auto, 'paused': self.paused[0] if self.paused else None}
            now = self.paused[1] if self.paused else time.time()  # angehalten: Zeit steht
            out['stage'] = self.proc[5]
            if self.proc[5] not in ('remux', 'logo', 'repeat', 'preview'):  # diese Schritte ohne Fortschritt
                pct = log_percent(os.path.join(self.proc[2], 'comskip.log'), getattr(self, 'log_at', 0))
                out['pct'] = pct
                out['left'] = remaining(now - getattr(self, 'stage_at', now), pct)
            return out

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
        try:
            gap = float(req.get('gap') if req.get('gap') is not None else self.settings()['gap'])
        except (TypeError, ValueError):
            gap = -1
        if not 0 <= gap <= MAX_GAP:
            raise ValueError(_('srv.ads_gap', n=MAX_GAP))
        days = max(1, min(365, int(req.get('days') if req.get('days') is not None else self.settings()['days'])))
        if req.get('previews') is not None:
            self.app.change(previews=bool(req['previews']))
        self.app.change(ads_mode=mode, ads_start=start, ads_end=end, ads_gap=gap, ads_days=days)
        self.idle_since = 0  # mit den neuen Einstellungen gleich wieder nachsehen
        if mode == 'off':
            self.stop()
        return self.summary()

    def stop(self):
        with self.lock:
            if self.proc:
                self.kill(self.proc[1])
                self.proc = None
            self.current = None

    def kill(self, p):
        """Beenden – ein angehaltener Prozess bekommt SIGTERM erst nach dem Fortsetzen."""
        p.terminate()
        if self.paused:
            idle.resume(p.pid)
            self.paused = None

    def busy(self):
        return idle.busy(self.app.tvh)

    def hold(self, p):
        """Läuft comskip: während einer Aufnahme oder Wiedergabe anhalten, im Leerlauf fortsetzen. Die angehaltene
        Zeit zählt nicht zur Laufzeit (Restzeit im Status)."""
        reason = self.busy()
        if reason and not self.paused:
            idle.pause(p.pid)
            self.paused = (reason, time.time())
            print('Werbesuche angehalten (%s)' % reason, flush=True)
        elif reason:
            self.paused = (reason, self.paused[1])
        elif self.paused:
            idle.resume(p.pid)
            gap = time.time() - self.paused[1]
            self.stage_at, self.started = self.stage_at + gap, self.started + gap
            self.paused = None
            print('Werbesuche fortgesetzt', flush=True)

    def set_learned(self, uuid, learned):
        """Ergebnis von learn.py festhalten ({} = nachgesehen, nichts zu ändern; None = wieder offen)."""
        with self.lock:
            r = self.results.get(uuid)
            if not r:
                return
            r = {k: v for k, v in r.items() if k != 'learned'}
            if learned is not None:
                r['learned'] = learned
            self.results[uuid] = r
            with open(os.path.join(DIR, uuid + '.json'), 'w') as f:
                json.dump(r, f)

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
                uuid, p, work, fn, wanted, stage = self.proc
                if p.poll() is None:
                    if not self.wanted or wanted or stage == 'preview':
                        self.hold(p)
                        return
                    self.kill(p)
                    p.wait(timeout=30)
                    self.proc, uuid = None, None
                else:
                    self.proc, self.paused = None, None
            else:
                uuid = None
        if uuid:
            self.after_run(uuid, p.returncode, work, fn, wanted, stage)
            return
        # Nichts mehr zu tun gewesen und nichts gewünscht: nicht jede Minute die ganze Aufnahmeliste holen
        events = getattr(self.app, 'events', None)
        pause = IDLE_CHECK_EVENTS if events and events.alive else IDLE_CHECK
        if not self.wanted and self.idle_since and time.time() - self.idle_since < pause:
            return
        if self.busy():  # nur im Leerlauf beginnen
            return
        uuid, fn, wanted = self.next()
        if not uuid:
            self.idle_since = time.time()
            return
        self.idle_since = 0
        work = os.path.join(DIR, 'arbeit')
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        self.run(uuid, comskip_cmd(fn, work), work, fn, wanted, None)
        self.started = time.time()

    def run(self, uuid, cmd, work, fn, wanted, stage):
        with self.lock:
            with open(os.path.join(work, 'comskip.log'), 'a') as log:  # Grund, falls comskip scheitert
                self.log_at, self.stage_at = log.tell(), time.time()  # Fortschritt dieses Laufs (active)
                self.proc = (uuid, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT), work, fn, wanted,
                             stage)

    def after_run(self, uuid, code, work, fn, wanted, stage):
        """comskip 0.82 stürzt bei manchen Dateien ab (Speicherzugriffsfehler), etwa mit AC3-5.1-Ton aus einer
        von ffmpeg geschriebenen (geschnittenen) Datei. Dann ein zweiter Versuch mit einer Kopie nur aus Bild und
        der ersten anderen Tonspur – gleich lang, die Zeiten der Werbeblöcke passen also auch zur Aufnahme."""
        copy = os.path.join(work, 'kopie.ts')
        if stage is None and crashed(code) and not find_edl(work):
            audio = fallback_audio(fn)
            try:
                room = shutil.disk_usage(work).free > os.path.getsize(fn) * 1.1 + 200e6
            except OSError:
                room = False
            if room:
                print('Werbesuche %s: comskip abgestürzt (%s), zweiter Versuch ohne AC3-Ton' % (fn, code), flush=True)
                self.run(uuid, ['nice', '-n', '19', 'ionice', '-c', '3', 'ffmpeg', '-v', 'error', '-nostdin', '-y',
                                '-i', fn, '-map', '0:v:0'] + (['-map', '0:%d' % audio] if audio is not None else [])
                         + ['-c', 'copy', '-f', 'mpegts', copy], work, fn, wanted, 'remux')
                return
            code = 'crash-noroom'
        elif stage == 'remux':
            if code == 0:
                self.run(uuid, comskip_cmd(copy, work), work, fn, wanted, 'retry')
                return
            code = 'ffmpeg %s' % code
        elif stage == 'logo':  # Fehlalarme sind aussortiert (oder die Prüfung scheiterte – dann gilt die EDL)
            self.repeat(uuid, self.logo_result(work).get('ads', read_edl(find_edl(work))), work, fn, wanted)
            return
        elif stage == 'repeat':  # Wiederholungssuche fertig (oder gescheitert – dann gilt die EDL wie sie ist)
            self.finish(uuid, 0, work, fn)
            return
        elif stage == 'preview':  # Vorschaubilder fertig (oder gescheitert – dann erzeugt sie der Player)
            from . import keyindex
            shutil.rmtree(work, ignore_errors=True)
            keyindex.build_async(fn)
            return
        edl = find_edl(work)
        blocks = read_edl(edl) if edl else []
        if blocks:  # nächster Schritt: Ist in einem Block das Senderlogo zu sehen, war es keine Werbung (logo.py)
            self.run(uuid, ['nice', '-n', '19', 'ionice', '-c', '3', sys.executable, logo.__file__, fn,
                            os.path.join(work, 'logo.json'), str(probe(fn)[0])]
                     + ['%s:%s' % (a, b) for a, b in blocks], work, fn, wanted, 'logo')
            return
        self.finish(uuid, code, work, fn, retried=stage == 'retry')

    def repeat(self, uuid, blocks, work, fn, wanted):
        """Nächster Schritt: nach den Blöcken Wiederholtes suchen (repeats.py)."""
        if not blocks:
            self.finish(uuid, 0, work, fn)
            return
        self.run(uuid, ['nice', '-n', '19', 'ionice', '-c', '3', sys.executable, repeats.__file__, fn,
                        os.path.join(work, 'repeats.json')] + self.programme(uuid, fn)
                 + ['%s:%s' % (a, b) for a, b in blocks], work, fn, wanted, 'repeat')

    @staticmethod
    def logo_result(work):
        try:
            with open(os.path.join(work, 'logo.json')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def programme(self, uuid, fn):
        """Beginn und Ende der Sendung in der Datei (ohne Vor-/Nachlauf) als Angabe für repeats.py."""
        from .marks import programme_marks  # marks.py importiert ads.py
        try:
            p = programme_marks(self.app, uuid, entry_info(self.app.tvh, uuid), probe(fn)[0])
        except (OSError, ValueError, KeyError, IndexError):
            return []
        return ['--sendung=%s:%s' % (p['start'] or 0, '' if p['end'] is None else p['end'])]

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
        ts = getattr(self.app, 'timeshift', None)  # kommt noch ein Anfang davor, erst danach suchen
        if self.settings()['mode'] != 'auto':
            self.pending = None
            return None, None, False
        since = time.time() - self.settings()['days'] * 86400
        todo = [e for e in sorted(entries, key=lambda e: -(e.get('start') or 0))
                if e['uuid'] not in done and not (ts and ts.pending(e['uuid'])) and (e.get('start') or 0) >= since and os.path.isfile(e.get('filename') or '')]
        self.pending = len(todo)
        if todo:
            return todo[0]['uuid'], todo[0]['filename'], False
        return None, None, False

    def finish(self, uuid, code, work, fn, retried=False):
        edl = find_edl(work)
        duration, offset = probe(fn)[:2]
        checked = self.logo_result(work)
        ads = checked.get('ads', read_edl(edl) if edl else [])
        res = {'at': int(time.time()), 'duration': duration, 'offset': offset, 'ads': ads}
        if checked.get('dropped'):
            res['dropped'] = checked['dropped']  # Fehlalarme, nur zum Nachsehen
        try:  # von repeats.py verlängerte Blöcke
            with open(os.path.join(work, 'repeats.json')) as f:
                rep = json.load(f)
            if ads and len(rep.get('ads') or []) == len(ads):
                res['ads'], res['repeats'] = rep['ads'], rep.get('repeats') or []
        except (OSError, ValueError):
            pass
        if code not in (0, 1) and not edl:  # comskip endet mit 1, wenn es keine Werbung findet
            res['error'] = (_('srv.ads_no_room') if code == 'crash-noroom' else
                            code if isinstance(code, str) else 'comskip %s' % code)
            if retried:
                res['error'] += ' ' + _('srv.ads_retried')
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
        with self.lock:
            self.results[uuid] = res
            if self.current == uuid:
                self.current = None
                self.save_wanted()
        if ads and getattr(self.app, 'learn', None):
            self.app.learn.scanned(uuid)
        from . import keyindex  # zusammen mit der Werbesuche: I-Bild-Verzeichnis für den Schnittmarken-Dialog
        if not self.preview(uuid, work, fn, duration):  # nacheinander, die Platte soll nicht springen
            keyindex.build_async(fn)

    def preview(self, uuid, work, fn, duration):
        """Letzter Schritt: Vorschaubilder für die Zeitleiste (previews.py)."""
        pv = getattr(self.app, 'previews', None)
        if not pv or not duration or not pv.enabled() or pv.ready(uuid, fn):
            return False
        os.makedirs(work, exist_ok=True)
        self.run(uuid, pv.command(uuid, fn, duration, 4, '.neu'), work, fn, False, 'preview')
        return True

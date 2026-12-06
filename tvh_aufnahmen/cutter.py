"""Aufnahmen nach den Schnittmarken (marks.py) wirklich schneiden – im Hintergrund, wenn sonst nichts passiert.

Auf Wunsch kommt eine Aufnahme in die Warteschlange. Geschnitten wird nur, solange keine Aufnahme läuft, niemand
etwas über TVHeadend schaut (Kodi, Live-TV), keine Wiedergabe der Oberfläche läuft und comskip nichts untersucht
– beginnt währenddessen etwas, wird abgebrochen und später neu angefangen. ffmpeg kopiert die Teile ohne
Neukodieren (wie beim geschnittenen Download) mit niedrigster Priorität in eine neue Datei daneben; erst wenn
deren Länge stimmt, ersetzt sie die Aufnahme (auf Wunsch bleibt das Original als „… .original.ts“ liegen).

Danach gelten die Marken als erledigt und werden gelöscht, ebenso die automatisch erkannte Werbung und der
Wiedergabestand – die Zeiten passen zur neuen Datei nicht mehr. TVHeadend behält den Eintrag mit demselben
Dateinamen."""
import json
import os
import shutil
import subprocess
import threading
import time

from .ads import DIR as ADS_DIR, probe
from .files import file_exists
from .i18n import _
from .marks import keep_parts, part_cmd
from .player import STREAMS
from .tvh import entry_info, running_recordings

STATE = os.path.expanduser('~/.cache/tvh-aufnahmen/schneiden.json')
TOLERANCE = 3.0  # Sekunden: so weit darf die Länge der neuen Datei von der Summe der Teile abweichen
HEADROOM = 200 * 1024 * 1024  # so viel muss auf der Platte zusätzlich frei bleiben


class Cutter:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.running = None  # (uuid, Popen, Abbruch-Event)
        try:
            with open(STATE) as f:
                self.state = json.load(f)
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault('queue', [])   # [{uuid, keep, title, at}]
        self.state.setdefault('done', {})    # uuid → {at, ok, error, saved}
        for q in self.state['queue']:
            q.pop('running', None)  # nach einem Neustart: von vorn

    def save(self):
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE + '.tmp', 'w') as f:
            json.dump(self.state, f)
        os.replace(STATE + '.tmp', STATE)

    def status(self):
        with self.lock:
            return {'queue': [dict(q) for q in self.state['queue']],
                    'running': self.running[0] if self.running else None,
                    'done': dict(self.state['done']), 'idle': self.idle_reason() is None}

    def request(self, uuid, keep):
        m = self.app.marks.get(uuid)
        if not m:
            raise ValueError(_('srv.cut_no_marks'))
        e = entry_info(self.app.tvh, uuid)
        if not file_exists(e.get('filename')):
            raise ValueError(_('srv.file_not_found'))
        with self.lock:
            self.state['queue'] = [q for q in self.state['queue'] if q['uuid'] != uuid]
            self.state['queue'].append({'uuid': uuid, 'keep': bool(keep), 'title': e.get('disp_title') or '',
                                        'at': int(time.time())})
            self.state['done'].pop(uuid, None)
            self.save()
        return self.status()

    def cancel(self, uuid):
        with self.lock:
            self.state['queue'] = [q for q in self.state['queue'] if q['uuid'] != uuid]
            if self.running and self.running[0] == uuid:
                self.running[2].set()
            self.save()
        return self.status()

    # ---------- Ruhe? ----------
    def idle_reason(self):
        """Warum gerade nicht geschnitten wird – oder None, wenn nichts los ist."""
        if STREAMS['n']:
            return 'play'
        ads = getattr(self.app, 'ads', None)
        if ads and ads.proc:
            return 'ads'
        try:
            if running_recordings(self.app.tvh):
                return 'rec'
            subs = self.app.tvh.call('status/subscriptions').get('entries', [])
        except OSError:
            return 'tvh'
        if any(s.get('title') not in ('epggrab', 'scan') for s in subs):
            return 'stream'
        return None

    # ---------- Takt (jede Minute aus jobs.py) ----------
    def step(self):
        with self.lock:
            if self.running or not self.state['queue']:
                return
            job = self.state['queue'][0]
        if self.idle_reason():
            return
        stop = threading.Event()
        with self.lock:
            self.running = (job['uuid'], None, stop)
        threading.Thread(target=self.work, args=(job, stop), daemon=True).start()

    def work(self, job, stop):
        uuid, result = job['uuid'], None
        try:
            result = self.cut(uuid, job.get('keep'), stop)
        except ValueError as e:
            result = {'ok': False, 'error': str(e)}
        except Exception as e:  # unerwartet: festhalten statt den Takt zu stören
            result = {'ok': False, 'error': repr(e)}
        with self.lock:
            self.running = None
            if result is None:  # abgebrochen, weil etwas los war – bleibt vorn in der Warteschlange
                self.save()
                return
            self.state['queue'] = [q for q in self.state['queue'] if q['uuid'] != uuid]
            self.state['done'][uuid] = dict(result, at=int(time.time()), title=job.get('title'))
            self.save()
        if result.get('ok'):
            self.app.jobs.notify(_('srv.n_cut_done', t=job.get('title') or ''), _('srv.n_cut_saved', mb=round(
                result.get('saved', 0) / 1048576)), 'scissors', 2)
        else:
            self.app.jobs.notify(_('srv.n_cut_failed', t=job.get('title') or ''), result.get('error') or '',
                                 'warning', 3)

    def cut(self, uuid, keep, stop):
        """Schneidet; None = abgebrochen (später neu), sonst {'ok': …}."""
        m = self.app.marks.get(uuid)
        if not m:
            raise ValueError(_('srv.cut_no_marks'))
        fn = entry_info(self.app.tvh, uuid).get('filename')
        if not file_exists(fn):
            raise ValueError(_('srv.file_not_found'))
        duration = probe(fn)[0]
        parts = keep_parts(m, duration)
        want = sum(b - a for a, b in parts)
        if not parts or want < 10:
            raise ValueError(_('srv.cut_failed'))
        size = os.path.getsize(fn)
        if shutil.disk_usage(os.path.dirname(fn)).free < size * want / max(1, duration) + HEADROOM:
            raise ValueError(_('srv.cut_no_space'))
        base, ext = os.path.splitext(fn)
        tmp = base + '.schnitt-tmp.ts'
        try:
            offset = 0.0
            with open(tmp, 'wb') as out:
                for a, b in parts:
                    cmd = ['ionice', '-c', '3'] + part_cmd(fn, a, b, offset, nice=19)  # niedrigste Priorität
                    p = subprocess.Popen(cmd, stdout=out, stderr=subprocess.DEVNULL)
                    with self.lock:
                        self.running = (uuid, p, stop)
                    while p.poll() is None:
                        if stop.wait(5) or self.idle_reason() not in (None, 'ads'):
                            p.kill()
                            p.wait()
                            return None
                    if p.returncode:
                        raise ValueError(_('srv.cut_failed'))
                    offset += b - a
            got = probe(tmp)[0]
            if abs(got - want) > max(TOLERANCE, want * 0.002):
                raise ValueError(_('srv.cut_length', got=round(got), want=round(want)))
            if keep:
                os.rename(fn, base + '.original' + ext)
            os.replace(tmp, fn if ext.lower() == '.ts' else base + '.ts')
            if ext.lower() != '.ts':  # andere Endung: TVHeadend den neuen Namen mitteilen
                self.app.tvh.call('dvr/entry/filemoved', src=fn, dst=base + '.ts')
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        self.after(uuid)
        return {'ok': True, 'saved': size - os.path.getsize(base + '.ts' if ext.lower() != '.ts' else fn),
                'kept': want}

    def after(self, uuid):
        """Marken, erkannte Werbung und Wiedergabestand gehören zur alten Datei – weg damit."""
        self.app.marks.delete(uuid)
        ads = getattr(self.app, 'ads', None)
        if ads:
            ads.results.pop(uuid, None)
            try:
                os.remove(os.path.join(ADS_DIR, uuid + '.json'))
            except OSError:
                pass
        try:  # nur die Position – „angesehen“ bleibt
            self.app.tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'playposition': 0}))
        except OSError:
            pass

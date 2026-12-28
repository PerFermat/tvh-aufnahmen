"""Anfang einer Sendung aus dem Timeshift-Puffer von TVHeadend retten.

Wer eine Sendung mit Timeshift ansieht (etwa in Kodi), hat das Gesehene noch im Puffer – TVHeadend löscht ihn beim
Umschalten. Startet auf demselben Sender eine Aufnahme, werden die passenden Minutendateien gesichert (harte Links:
kein Platz, kein Lesen) und nach der Aufnahme im Leerlauf nahtlos davor gesetzt (tsbuffer.join). Auch eine schon
beendete Sendung lässt sich so speichern, soweit sie noch im Puffer ist.

Anders als Werbesuche und Schnitt läuft das Davorsetzen auch, während jemand fernsieht – beim Aufnehmen ist das der
Normalfall –, dann aber gebremst (Pace). Nur eine laufende Aufnahme oder Wiedergabe des Tools hält es auf."""
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import uuid as uuidlib

from . import idle
from .ads import probe
from .cutter import HEADROOM, tmp_path
from .i18n import _
from .recordings import NO_EXTRA, create_entry
from .tsbuffer import DVBSUB, PRIVATE, VIDEO, Stopped, Unreadable, Writer, join, make_tables, packets, write
from .tvh import entry_info, running_recordings

STATE = os.path.expanduser('~/.cache/tvh-aufnahmen/timeshift.json')
DIRNAME = '.tvh-aufnahmen-timeshift'
TICK = 10          # Sekunden
MINUTE = 60
MIN_GAIN = 20      # so viele Sekunden muss der Puffer mindestens bringen
AFTER_REC = 30     # so weit über den Beginn der Aufnahme hinaus sichern (zum Wiederfinden des Anschlusses)
RATE = 10 * 1024 * 1024  # Byte/s (Lesen und Schreiben zusammen), solange jemand fernsieht
SYNC = 1024 * 1024  # so oft auf die Platte schreiben lassen – sonst kommt es später als ein einziger Schwall


def name_time(path):
    """Beginn einer Minutendatei in Sekunden seit Beginn des Puffers."""
    return int(path.rsplit('-', 1)[1]) / 1e6


def read_dir(folder):
    """Minutendateien eines Puffers, der Reihe nach, und der Zeitpunkt, an dem er begann: Eine Datei endet, wenn die
    nächste beginnt – deren Name sagt, wie lange nach dem Beginn das war. (None: noch keine zwei Dateien.)"""
    try:
        names = [n for n in os.listdir(folder) if re.fullmatch(r'tvh-\d+', n)]
    except OSError:
        return [], None
    files = sorted((os.path.join(folder, n) for n in names), key=name_time)
    starts = []
    for a, b in zip(files, files[1:]):
        try:
            starts.append(os.path.getmtime(a) - name_time(b))
        except OSError:
            pass
    starts.sort()
    return files, starts[len(starts) // 2] if starts else None


def is_viewer(sub):
    title = sub.get('title') or ''
    return bool(sub.get('channel')) and not title.startswith('DVR') and title not in ('epggrab', 'scan')


def assign(dirs, subs):
    """Puffer den Zuschauern zuordnen – beide begannen im selben Augenblick. {Ordner: Sendername}; was nicht
    eindeutig ist (zwei Sender fast gleichzeitig begonnen), bleibt weg."""
    out = {}
    for folder, start in dirs.items():
        names = {s['channel'] for s in subs if is_viewer(s) and abs((s.get('start') or 0) - start) <= 4}
        if len(names) == 1:
            out[folder] = names.pop()
    return out


class Pace:
    """Bremst das Zusammenfügen, solange jemand fernsieht, und bricht ab, sobald aufgenommen wird. busy() wie
    idle.busy: None, 'stream' oder ein Grund aufzuhören. job['urgent']: jemand wartet darauf – dann nie abbrechen,
    nur bremsen; job['cancel']: nicht mehr gewünscht."""
    def __init__(self, busy, job=None):
        self.busy, self.asked, self.slow, self.job = busy, 0, False, job or {}
        self.since, self.done, self.dirty = time.time(), 0, 0
        self.total = 0  # insgesamt gelesen und geschrieben, für die Fortschrittsanzeige

    def __call__(self, n, out=None):
        now = time.time()
        self.total += n
        if now - self.asked >= 5:  # nicht bei jedem Stück TVHeadend fragen
            why = self.busy()
            if self.job.get('cancel') or why not in (None, 'stream') and not self.job.get('urgent'):
                raise Stopped(why)
            self.asked, self.slow, self.since, self.done = now, why is not None, now, 0
        if not self.slow:
            return
        self.done += n
        self.dirty += n if out else 0
        if self.dirty >= SYNC:
            self.dirty = 0
            os.fdatasync(out.fileno())
        ahead = self.done / RATE - (time.time() - self.since)
        if ahead > 0:
            time.sleep(ahead)


class Timeshift:
    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        self.running = None  # Auftrag, der gerade zusammengefügt wird
        self.results = {}  # uuid → {ok, uuid} oder {error}: für den, der am Bildschirm darauf wartet
        self.rushing = set()  # uuids, für die rush() läuft
        try:
            with open(STATE) as f:
                self.state = json.load(f)
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault('jobs', [])
        self.state.setdefault('handled', [])  # Aufnahmen, über die schon entschieden ist

    def save(self):
        with self.lock:
            self.state['handled'] = self.state['handled'][-200:]
            os.makedirs(os.path.dirname(STATE), exist_ok=True)
            with open(STATE + '.tmp', 'w') as f:
                json.dump(self.state, f)
            os.replace(STATE + '.tmp', STATE)

    # ---------- Puffer ----------
    def config(self):
        try:
            with open(os.path.join(self.app.cfg.get('tvhconf') or '', 'timeshift', 'config')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def on_demand(self):
        return bool(self.config().get('ondemand'))

    def root(self):
        """Ordner der Puffer oder None (Timeshift aus, nur im Arbeitsspeicher, TVHeadend auf anderem Rechner)."""
        conf, c = self.app.cfg.get('tvhconf') or '', self.config()
        if not conf or not c.get('enabled') or c.get('ram_only'):
            return None
        return os.path.join(c.get('path') or os.path.join(conf, 'timeshift'), 'buffer')

    def auto(self):
        return self.app.cfg.get('timeshift_auto', True)

    def configure(self, req):
        self.app.change(**{'timeshift_' + k: bool(req[k]) for k in ('auto', 'player') if k in req})
        return self.status()

    def status(self):
        with self.lock:
            return {'available': bool(self.root()), 'auto': bool(self.auto()),
                    'player': bool(self.app.cfg.get('timeshift_player', True)),
                    'jobs': [{k: j.get(k) for k in ('uuid', 'title', 'kind', 'state', 'at', 'ask')} for j in self.state['jobs']]}

    def buffers(self, subs=None):
        """[{dir, epoch, from, to, name, channel}] – laufende Puffer mit ihrem Sender."""
        root = self.root()
        if not root:
            return []
        if subs is None:
            subs = self.app.tvh.call('status/subscriptions').get('entries', [])
        if not any(is_viewer(s) for s in subs):  # niemand schaut: die Platte nicht wecken
            return []
        try:
            dirs = {d: read_dir(d) for d in (os.path.join(root, n) for n in os.listdir(root))}
        except OSError:
            return []
        dirs = {d: x for d, x in dirs.items() if x[1] is not None and os.access(x[0][0], os.R_OK)}
        names = assign({d: x[1] for d, x in dirs.items()}, subs)
        if not names:
            return []
        chans = {}
        for c in self.app.tvh.call('channel/grid', limit=100000).get('entries', []):
            chans.setdefault(c.get('name'), []).append(c['uuid'])
        return [{'dir': d, 'epoch': dirs[d][1], 'from': dirs[d][1] + name_time(dirs[d][0][0]), 'to': time.time(),
                 'name': n, 'channel': chans[n][0]} for d, n in names.items() if len(chans.get(n, ())) == 1]

    def best(self, channel, start, stop):
        """Der Puffer des Senders, der am meisten von start … stop enthält – oder None."""
        have = [(min(stop, b['to']) - max(start, b['from']), b) for b in self.buffers() if b['channel'] == channel]
        gain, b = max(have, key=lambda x: x[0], default=(0, None))
        return b if gain >= MIN_GAIN else None

    def coverage(self, channel, start, stop):
        """Was von einer Sendung im Puffer liegt: {from, to, full} oder {}; pending: wird schon gesichert."""
        start, stop, now = int(start), int(stop), time.time()
        if start > now:
            return {}
        with self.lock:
            if any(j['channel'] == channel and j.get('ev_start') == start for j in self.state['jobs']):
                return {'pending': True}
        b = self.best(channel, start, min(stop, now))
        if not b:
            return {}
        res = {'from': max(start, b['from']), 'to': min(stop, now),
               'full': b['from'] <= start + 5 and stop <= now, 'start_ok': b['from'] <= start + 5}
        if stop > now:  # läuft noch: ab wann „von Anfang an“ aufgenommen würde – mit Vorlauf, soweit im Puffer
            res['rec_from'] = max(start - self.padding(channel)[0], b['from'])
        return res

    # ---------- Aufträge ----------
    def padding(self, channel):
        """Vor-/Nachlauf in Sekunden: vom Sender, sonst aus dem ersten Aufnahmeprofil."""
        try:
            prof = (self.app.tvh.call('dvr/config/grid').get('entries') or [{}])[0]
            chan = entry_info(self.app.tvh, channel)
        except (OSError, LookupError, ValueError):
            return 0, 0
        return tuple(60 * max(0, int(chan.get(a) or prof.get(b) or 0)) for a, b in (
            ('dvr_pre_time', 'pre-extra-time'), ('dvr_pst_time', 'post-extra-time')))

    def add(self, b, **job):
        folder = os.path.join(self.app.recdir, DIRNAME, uuidlib.uuid4().hex)
        os.makedirs(folder)
        job.update(dir=folder, src=b['dir'], epoch=b['epoch'], channel=b['channel'], name=b['name'], state='collect',
                   at=int(time.time()))
        with self.lock:
            self.state['jobs'].append(job)
            self.collect(job)
            self.save()
        return job

    def front(self, uuid, b, ev_start, want, rec_start, title, ask=False):
        """Den Anfang für die Aufnahme uuid sichern: ab want bis kurz nach ihrem Beginn. ask: anderswo gestartet –
        erst beim Abspielen oder Bearbeiten fragen, ob er davor soll (offer)."""
        with self.lock:
            if uuid not in self.state['handled']:
                self.state['handled'].append(uuid)
        return self.add(b, kind='front', uuid=uuid, ev_start=int(ev_start), want=want, until=rec_start + AFTER_REC,
                        title=title, ask=ask)

    def record(self, ev, record, front):
        """„Aufnehmen“ in den Details: record() plant die Aufnahme; front: mit Anfang aus dem Puffer (True), ohne
        (False) oder wie eingestellt (None)."""
        b = None
        if front and ev and ev.get('channelUuid'):
            pre = self.padding(ev['channelUuid'])[0]
            b = self.best(ev['channelUuid'], ev['start'] - pre, min(ev['stop'], time.time()))
        res = record()
        with self.lock:
            if front is False:
                self.state['handled'].append(res['uuid'])
                self.save()
            elif b:
                self.front(res['uuid'], b, ev['start'], ev['start'] - pre, time.time(), ev.get('title') or '')
        return dict(res, front=bool(b))

    def keep(self, ev):
        """Eine beendete Sendung ganz aus dem Puffer speichern."""
        if not ev:
            raise ValueError(_('srv.event_gone'))
        ch, start, stop = ev['channelUuid'], int(ev['start']), int(ev['stop'])
        if self.coverage(ch, start, stop).get('pending'):
            raise ValueError(_('srv.ts_pending'))
        if stop > time.time():
            raise ValueError(_('srv.end_in_past'))
        pre, post = self.padding(ch)
        b = self.best(ch, start, stop)
        if not b:
            raise ValueError(_('srv.ts_gone'))
        info = {k: ev.get(k) for k in ('title', 'subtitle', 'description', 'summary', 'seasonNumber', 'episodeNumber',
                                       'image') if ev.get(k)}
        self.add(b, kind='event', ev_start=start, ev_stop=stop, want=start - pre, until=stop + post,
                 title=ev.get('title') or '', info=info)
        return self.status()

    def collect(self, job):
        """Neue Minutendateien sichern. Fertig, sobald das Ende gesichert ist oder der Puffer verschwunden ist."""
        files, epoch = read_dir(job['src'])
        same = epoch is not None and abs(epoch - job['epoch']) < 5  # die Nummer könnte neu vergeben sein
        reached = False
        for i, f in enumerate(files if same else []):
            begin = job['epoch'] + name_time(f)
            end = job['epoch'] + name_time(files[i + 1]) if i + 1 < len(files) else time.time()
            if end < job['want'] - 15:  # etwas früher: es beginnt mit dem I-Bild davor
                continue
            if begin > job['until']:
                reached = True
                break
            dst = os.path.join(job['dir'], os.path.basename(f))
            try:
                if not os.path.exists(dst):
                    os.link(f, dst)
            except FileNotFoundError:
                continue
            except OSError:  # andere Platte: kopieren, sobald die Datei fertig ist
                if i + 1 < len(files):
                    self.copy(f, dst)
        if reached or not same or time.time() > job['until'] + 3 * MINUTE:
            job['state'] = 'wait'

    @staticmethod
    def copy(src, dst):
        try:
            if shutil.disk_usage(os.path.dirname(dst)).free < os.path.getsize(src) + HEADROOM:
                return
            shutil.copyfile(src, dst + '.neu')
            os.replace(dst + '.neu', dst)
        except OSError as e:
            print('Timeshift sichern: %s' % e, flush=True)

    def drop(self, job):
        shutil.rmtree(job['dir'], ignore_errors=True)
        with self.lock:
            self.state['jobs'] = [j for j in self.state['jobs'] if j['dir'] != job['dir']]
            self.save()

    # ---------- alle 10 Sekunden ----------
    def start(self):
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        self.sweep()
        while True:
            try:
                self.watch()
            except OSError:  # TVHeadend gerade nicht erreichbar
                pass
            except Exception as e:  # ein Fehler darf die Überwachung nicht beenden
                print('Timeshift: %r' % e, flush=True)
            time.sleep(TICK if self.root() else 6 * TICK)

    def sweep(self):
        """Gesicherte Dateien ohne Auftrag (Absturz beim Anlegen) wegräumen."""
        base = os.path.join(self.app.recdir or '', DIRNAME)
        known = {os.path.basename(j['dir']) for j in self.state['jobs']}
        for n in os.listdir(base) if self.app.recdir and os.path.isdir(base) else []:
            if re.fullmatch('[0-9a-f]{32}', n) and n not in known:
                shutil.rmtree(os.path.join(base, n), ignore_errors=True)

    def watch(self):
        with self.lock:
            todo = [j for j in self.state['jobs'] if j['state'] == 'collect']
            for j in todo:
                self.collect(j)
            if todo:
                self.save()
        if not self.auto() or not self.root():
            return
        subs = self.app.tvh.call('status/subscriptions').get('entries', [])
        dvr = {s.get('channel'): s.get('start') for s in subs if (s.get('title') or '').startswith('DVR')}
        if not dvr or not any(is_viewer(s) for s in subs):
            return
        new = [e for e in running_recordings(self.app.tvh) if e['uuid'] not in self.state['handled']]
        found = self.buffers(subs) if new else []
        for e in new:
            began = dvr.get(e.get('channelname')) or time.time()
            b = next((b for b in found if b['channel'] == e.get('channel')), None)
            start, want = int(e.get('start') or 0), int(e.get('start_real') or e.get('start') or 0)
            if b and start < began - MIN_GAIN and b['from'] < began - MIN_GAIN:
                self.front(e['uuid'], b, start, want, began, e.get('disp_title') or '', ask=True)
            elif b or time.time() - began > 90:  # rechtzeitig begonnen bzw. kein Puffer
                self.state['handled'].append(e['uuid'])
            else:
                continue
            self.save()

    # ---------- Zusammenfügen, im Leerlauf (Takt aus jobs.py) ----------
    def pending(self, uuid):
        """Wird vor diese Aufnahme noch etwas gesetzt? Dann lohnt die Werbesuche noch nicht."""
        with self.lock:
            return any(j.get('uuid') == uuid and not j.get('ask') for j in self.state['jobs'])

    def front_job(self, uuid):
        with self.lock:
            return next((j for j in self.state['jobs'] if j['kind'] == 'front' and j.get('uuid') == uuid), None)

    def recording(self, job):
        return entry_info(self.app.tvh, job['uuid']).get('sched_status') in ('recording', 'scheduled')

    def offer(self, uuid):
        """Vor dem Abspielen oder Bearbeiten: Liegt der Anfang noch gesichert bereit? {from, rec, start, urgent} oder
        {} – auch solange die Aufnahme noch läuft (dann geht es noch nicht)."""
        job = self.front_job(uuid)
        files = self.files(job) if job else []
        if not files or self.recording(job):
            return {}
        return {'from': max(job['want'], job['epoch'] + name_time(files[0])), 'rec': job['until'] - AFTER_REC,
                'start': job['ev_start'], 'urgent': bool(job.get('urgent'))}

    def hurry(self, uuid, start=False):
        """Jemand wartet: den Anfang jetzt davorsetzen, auch wenn sonst etwas läuft. Wird jede Sekunde gefragt und
        gibt {pct, since} zurück, am Ende einmal das Ergebnis ({ok, uuid} oder {error})."""
        with self.lock:
            job, res = self.front_job(uuid), self.results.pop(uuid, None)
            if res and not (start and job):  # beim Anfangen: Ergebnis eines früheren Versuchs
                return res
            if not job:
                raise ValueError(_('srv.ts_gone'))
            if uuid not in self.rushing:
                if self.recording(job):
                    raise ValueError(_('srv.ts_recording'))
                job.update(urgent=True, ask=False)
                self.save()
                self.rushing.add(uuid)
                threading.Thread(target=self.rush, args=(uuid, job), daemon=True).start()
            run = self.running if self.running and self.running['dir'] == job['dir'] else None
        if not run:
            return {'pct': None}
        done = run['pace'].total if run.get('pace') else 0
        return {'pct': min(99, int(100 * done / max(1, run.get('expect') or 1))), 'since': int(time.time() - run['since'])}

    def rush(self, uuid, job):
        try:
            with idle.first():
                while job.get('urgent') and self.front_job(uuid) is job:
                    if not self.running:
                        self.step(job)
                    time.sleep(1)
        finally:
            with self.lock:
                self.rushing.discard(uuid)

    def discard(self, uuid):
        """„Nein“: den gesicherten Anfang endgültig löschen."""
        with self.lock:
            job = self.front_job(uuid)
            if job and self.running and self.running['dir'] == job['dir']:
                job['cancel'] = True  # wird gerade gelesen: hört gleich auf und räumt dann weg
            elif job:
                self.drop(job)
        return self.status()

    def forget_deleted(self):
        """Gesicherte Anfänge, zu denen es keine Aufnahme mehr gibt. Erst nach mehreren Malen: Beim Start kennt
        TVHeadend seine Einträge noch nicht."""
        with self.lock:
            jobs = [j for j in self.state['jobs'] if j.get('ask')]
        for j in jobs:
            try:
                entry_info(self.app.tvh, j['uuid'])
                j['missed'] = 0
            except ValueError:
                j['missed'] = j.get('missed', 0) + 1
                if j['missed'] >= 10:
                    self.drop(j)
            except (OSError, LookupError):
                return

    def busy(self):
        return idle.busy(self.app.tvh)

    def step(self, urgent=None):
        """Den nächsten Auftrag beginnen, wenn es gerade passt; urgent: diesen sofort (rush)."""
        if not urgent:
            self.forget_deleted()
        with self.lock:
            job = urgent or next((j for j in self.state['jobs'] if j['state'] == 'wait' and not j.get('ask')), None)
            if self.running or not job or job['state'] != 'wait':
                return
        cutter, ads = self.app.cutter, getattr(self.app, 'ads', None)
        if cutter.running or any(p['state'] == 'running' for u, p in list(cutter.prep.items())
                                 if not urgent or u == job['uuid']):
            return
        if not urgent and ads and ads.proc and not ads.paused:  # sucht gerade Werbung (angehalten, solange jemand fernsieht)
            return
        if not urgent and self.busy() not in (None, 'stream'):
            return
        with cutter.lock:
            if cutter.running or cutter.state.get('install'):
                return
            cutter.running = (job['dir'], None, threading.Event())  # solange nicht schneiden
        self.running = dict(job, since=int(time.time()))
        threading.Thread(target=self.work, args=(job,), daemon=True).start()

    def work(self, job):
        uuid = job.get('uuid')
        try:
            ok = self.join_front(job) if job['kind'] == 'front' else self.make_event(job)
            if ok:
                self.drop(job)
                self.results[uuid] = {'ok': True, 'uuid': ok}
                self.app.jobs.notify(_('srv.n_ts_done', t=job['title']), _('srv.n_ts_done_' + job['kind']), 'rewind', 2)
        except Stopped:  # eine Aufnahme beginnt: später von vorn – oder nicht mehr gewünscht
            if job.get('cancel'):
                self.drop(job)
        except LookupError:
            if job['kind'] == 'front' and self.as_event(job):
                self.results[uuid] = {'error': _('srv.ts_own')}
                return
            self.fail(job, _('srv.ts_no_join'))
        except (OSError, ValueError) as e:
            if type(e) is not urllib.error.URLError:  # TVHeadend nicht erreichbar: ohne Zählen später wieder
                self.fail(job, str(e))
        except Exception as e:  # unerwartet: die Aufnahme ist unverändert, nicht endlos wiederholen
            self.fail(job, repr(e))
        finally:
            self.running = None
            with self.app.cutter.lock:
                self.app.cutter.running = None

    def fail(self, job, err):
        """Bis zu dreimal versuchen (TVHeadend könnte gerade neu starten), dann aufgeben. Die Aufnahme bleibt."""
        print('Timeshift „%s“: %s' % (job['title'], err), flush=True)
        job['tries'] = job.get('tries', 0) + 1
        if job.pop('urgent', None):
            self.results[job.get('uuid')] = {'error': err}
        if job['tries'] < 3:
            return self.save()
        self.drop(job)
        self.app.jobs.notify(_('srv.n_ts_failed', t=job['title']), err, 'warning', 3)

    def as_event(self, job):
        """Der Anschluss an die Aufnahme fehlt (z. B. vorher umgeschaltet): den Anfang als eigene Aufnahme retten."""
        try:
            e = entry_info(self.app.tvh, job['uuid'])
        except (OSError, LookupError, ValueError):
            return False
        with self.lock:
            job.pop('urgent', None)
            job.update(kind='event', ev_stop=int(min(job['until'] - AFTER_REC, e.get('stop') or job['until'])),
                       title=job['title'] + ' (Timeshift)', uuid=None, tries=0,
                       info={'title': job['title'] + ' (Timeshift)', 'subtitle': e.get('disp_subtitle') or '',
                             'description': e.get('disp_description') or ''})
            self.save()
        return True

    @staticmethod
    def files(job):
        return read_dir(job['dir'])[0]

    def join_front(self, job):
        """Die uuid der ergänzten Aufnahme (kann neu sein) oder None: unterbrochen (später noch einmal)."""
        try:
            e = entry_info(self.app.tvh, job['uuid'])
        except ValueError:  # Aufnahme inzwischen gelöscht
            self.drop(job)
            return None
        if e.get('sched_status') in ('recording', 'scheduled'):
            job.pop('urgent', None)
            return None
        fn, files = e.get('filename') or '', self.files(job)
        if not os.path.isfile(fn):
            self.drop(job)
            return None
        if not files:
            raise ValueError(_('srv.ts_gone'))
        size, tmp = os.path.getsize(fn), tmp_path(fn)
        if shutil.disk_usage(os.path.dirname(fn)).free < size + sum(map(os.path.getsize, files)) * 1.1 + HEADROOM:
            raise ValueError(_('srv.cut_no_space'))
        first = (job['want'] - job['epoch'])
        pace, sizes = Pace(self.busy, job), [os.path.getsize(f) for f in files]
        # alles einmal lesen und schreiben; vorher sucht join den Anschluss (letzte Minuten) und das erste I-Bild
        self.running.update(pace=pace, expect=2 * size + 2 * sum(sizes) + sum(sizes[-2:]) + sizes[0])
        try:
            got = join(files, fn, tmp, first * 1e6, pace)
            at, extra = got
            total, old = probe(tmp)[0], probe(fn)[0]
            if abs(total - old - extra) > 3 or extra < 1:
                raise ValueError(_('srv.cut_length', got=round(total), want=round(old + extra)))
            begin = job['epoch'] + at / 1e6
            pl = {'fn': fn, 'want': total, 'size': size, 'front': total - old,
                  'times': times(begin, total, int(e.get('start') or begin), int(e.get('stop') or 0))}
            res = self.app.cutter.install(job['uuid'], pl, tmp, False, job['title'])
            return res.get('uuid') or job['uuid']
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def make_event(self, job):
        files = self.files(job)
        if not files:
            raise ValueError(_('srv.ts_gone'))
        size = sum(map(os.path.getsize, files))
        if shutil.disk_usage(self.app.recdir).free < size * 1.1 + HEADROOM:
            raise ValueError(_('srv.cut_no_space'))
        tracks = self.tracks(job['channel'], files)
        title = job['info'].get('title') or job['title'] or job['name']
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '-', title).strip('. ')[:120] or 'Timeshift'
        folder = os.path.join(self.app.recdir, safe)
        os.makedirs(folder, exist_ok=True)
        base = os.path.join(folder, safe + time.strftime('%Y-%m-%d', time.localtime(job['ev_start'])))
        fn, n = base + '.ts', 0
        while os.path.exists(fn):
            n += 1
            fn = '%s-%d.ts' % (base, n)
        tmp = tmp_path(fn)
        try:
            with open(tmp, 'wb') as out:
                pcr = next(t['pid'] for t in tracks if t['kind'] in VIDEO)
                w = Writer(out, make_tables(tracks, pcr), pcr, {t['track']: (t['pid'], t['sid']) for t in tracks}, 0)
                got = write(files, w, (job['want'] - job['epoch']) * 1e6, None, Pace(self.busy),
                            (job['until'] - job['epoch']) * 1e6)
                out.flush()
                os.fsync(out.fileno())
            total = probe(tmp)[0]
            if abs(total - got[1]) > 3 or total < 1:
                raise ValueError(_('srv.cut_length', got=round(total), want=round(got[1])))
            os.link(tmp, fn)  # schlägt fehl, statt eine Datei zu überschreiben
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        lang, i = self.app.cfg.get('lang') or 'ger', job['info']
        conf = {'enabled': True, 'channel': job['channel'], 'channelname': job['name'], 'title': {lang: title},
                'comment': _('srv.ts_comment'), 'files': [{'filename': fn}],
                **times(job['epoch'] + got[0] / 1e6, total, job['ev_start'], job['ev_stop'])}
        for k in ('subtitle', 'description', 'summary'):
            if i.get(k):
                conf[k] = {lang: i[k]}
        if i.get('image'):
            conf['image'] = i['image']
        if i.get('episodeNumber'):
            conf['episode'] = ('Season %s.' % i['seasonNumber'] if i.get('seasonNumber') else '') + \
                'Episode %s' % i['episodeNumber']
        try:
            if not create_entry(self.app.tvh, conf):
                raise ValueError(_('srv.entry_not_created', f=os.path.basename(fn)))
        except (OSError, ValueError):
            os.remove(fn)  # die gesicherten Minuten bleiben für den nächsten Versuch
            raise
        return True

    def tracks(self, channel, files, kinds=None):
        """Bild-, Ton- und Untertitelspuren im Puffer, mit der Sprache aus den Angaben des Senders."""
        if kinds is None:
            kinds = {}
            for f in dict.fromkeys((files[0], files[len(files) // 2], files[-1])):
                for p in packets(f):
                    kinds.setdefault(p.track, p.kind)
        langs = {}
        try:
            for svc in entry_info(self.app.tvh, channel).get('services') or []:
                for s in self.app.tvh.call('service/streams', uuid=svc).get('streams', []):
                    langs.setdefault(s.get('index'), s.get('language'))
        except (OSError, LookupError, ValueError):
            pass
        if not any(k in VIDEO for k in kinds.values()):
            raise Unreadable(_('srv.ts_gone'))
        return [{'track': t, 'kind': k, 'pid': 0x100 + n, 'lang': langs.get(t) or '',
                 'sid': 0xe0 if k in VIDEO else 0xbd if k in PRIVATE or k == DVBSUB else 0xc0}
                for n, (t, k) in enumerate(sorted(kinds.items(), key=lambda x: (x[1] not in VIDEO, x[0])))]


def times(begin, seconds, start, stop):
    """Zeiten für den Eintrag in TVHeadend: Beginn und Ende der Sendung, was die Datei darüber hinaus enthält, als
    Vor-/Nachlauf (ganze Minuten). Fehlt der Anfang der Sendung, beginnt der Eintrag mit der Datei."""
    end = begin + seconds
    start = max(start, int(begin))
    stop = int(min(stop, end)) if stop > start else int(end)
    return {'start': start, 'stop': stop, 'start_extra': round((start - begin) / 60) or NO_EXTRA,
            'stop_extra': round((end - stop) / 60) or NO_EXTRA}

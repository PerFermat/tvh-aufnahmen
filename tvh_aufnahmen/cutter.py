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

from . import idle, joins, keyindex
from .ads import probe
from .files import file_exists
from .i18n import _
from .marks import auto_marks, keep_parts, part_cmd, snap_parts
from .player import STREAMS
from .recordings import NO_EXTRA, copy_conf, create_copy, episode_text, file_details
from .tvh import entry_info, file_moved, running_recordings

STATE = os.path.expanduser('~/.cache/tvh-aufnahmen/schneiden.json')
TOLERANCE = 3.0  # Sekunden: so weit darf die Länge der neuen Datei von der Summe der Teile abweichen
HEADROOM = 200 * 1024 * 1024  # so viel muss auf der Platte zusätzlich frei bleiben
THROTTLE = 20 * 1024 * 1024  # Byte/s beim Schneiden, solange eine Aufnahme läuft
PREP_KEEP = 6 * 3600  # vorbereitete geschnittene Fassungen so lange aufheben


TMP_SUFFIX = '.schnitt-tmp.ts'
PREP_DIRNAME = '.tvh-aufnahmen-schnitt'


def tmp_path(fn):
    """Arbeitsdatei beim Schneiden im Hintergrund: neben der Aufnahme (gleiche Platte – danach nur umbenannt), mit
    Punkt davor versteckt – so erscheint sie nicht unter „Nicht eingetragene Dateien“ (files.scan)."""
    d, name = os.path.split(fn)
    return os.path.join(d, '.' + os.path.splitext(name)[0] + TMP_SUFFIX)


def fsync_path(path):
    """Datei oder Ordner auf die Platte bringen, bevor umgeschaltet wird (manche Dateisysteme können das nicht)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def keep_name(fn):
    """Name fürs aufbewahrte Original: „… .original.ts“, ist der schon vergeben „… .original-2.ts“ usw. – ein
    Original aus einem früheren Schnitt wird nie überschrieben. Gibt (Name, neu anzulegen?) zurück."""
    base, ext = os.path.splitext(fn)
    n = 1
    while True:
        p = base + ('.original' if n == 1 else '.original-%d' % n) + ext
        if not os.path.exists(p):
            return p, True
        if os.path.samefile(p, fn):
            return p, False
        n += 1


def leftovers(recdir):
    """Arbeitsdateien, die nach einem Neustart niemand mehr braucht: Schnitt-Arbeitsdateien (auch die früheren
    sichtbaren „….schnitt-tmp.ts“) und alles im Ordner der Schnitt-Vorbereitung."""
    for root, dirs, files in os.walk(recdir):
        in_prep = os.path.basename(root) == PREP_DIRNAME
        for f in files:
            if in_prep or f.endswith(TMP_SUFFIX):
                yield os.path.join(root, f)


class Cutter:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.running = None  # (uuid, Popen, Abbruch-Event)
        self.prep = {}  # uuid → vorbereitete geschnittene Fassung (siehe prepare)
        self.swept = False  # Reste abgebrochener Schnitte schon weggeräumt (siehe cleanup)?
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
            f.flush()
            os.fsync(f.fileno())  # der Vermerk beim Einsetzen (install) muss einen Absturz überstehen
        os.replace(STATE + '.tmp', STATE)

    def progress(self):
        """Laufender Schnitt: {since, pct} – Anteil der geschriebenen an den erwarteten Bytes."""
        p = getattr(self, 'prog', None) or {}
        if not self.running or not p:
            return {'since': 0, 'pct': None}
        return {'since': int(p['at']), 'pct': min(99, int(p['done'] * 100 / max(1, p['expect'])))}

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
        if any(p['state'] == 'running' for p in self.prep.values()):
            return 'prep'  # gerade wird für einen Download vorbereitet
        ads = getattr(self.app, 'ads', None)
        if ads and ads.proc:
            return 'ads'
        return idle.busy(self.app.tvh)

    # ---------- Takt (jede Minute aus jobs.py) ----------
    def step(self):
        self.resume()
        try:
            self.fix_episodes()
        except OSError:  # TVHeadend noch nicht bereit – beim nächsten Takt wieder
            pass
        self.cleanup()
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
            result = self.cut(uuid, job.get('keep'), stop, job.get('title'))
        except ValueError as e:
            result = {'ok': False, 'error': str(e)}
        except Exception as e:  # unerwartet: festhalten statt den Takt zu stören
            result = {'ok': False, 'error': repr(e)}
        with self.lock:
            self.running = None
            if result is None:  # abgebrochen, weil etwas los war – bleibt vorn in der Warteschlange
                self.save()
                return
            if not result.get('ok'):  # Erfolg trägt finish() ein
                self.state['queue'] = [q for q in self.state['queue'] if q['uuid'] != uuid]
                self.state['done'][uuid] = dict(result, at=int(time.time()), title=job.get('title'))
            self.save()
        if result.get('ok'):
            self.app.jobs.notify(_('srv.n_cut_done', t=job.get('title') or ''), _('srv.n_cut_saved', mb=round(
                result.get('saved', 0) / 1048576)), 'scissors', 2)
        else:
            self.app.jobs.notify(_('srv.n_cut_failed', t=job.get('title') or ''), result.get('error') or '',
                                 'warning', 3)

    def plan(self, uuid, auto=False):
        """Datei, Teile, Länge danach und Größe für eine Aufnahme mit Schnittmarken – ohne gespeicherte Marken
        für den Download nach der erkannten Werbung und Vor-/Nachlauf (auto=True, marks.auto_marks)."""
        m = self.app.marks.get(uuid) or (auto_marks(self.app, uuid) if auto else None)
        if not m:
            raise ValueError(_('srv.cut_no_marks'))
        fn = entry_info(self.app.tvh, uuid).get('filename')
        if not file_exists(fn):
            raise ValueError(_('srv.file_not_found'))
        duration = probe(fn)[0]
        parts = snap_parts(fn, keep_parts(m, duration), duration)
        want = sum(b - a for a, b in parts)
        if not parts or want < 10:
            raise ValueError(_('srv.cut_failed'))
        size = os.path.getsize(fn)
        expect = size * want / max(1.0, duration)
        if shutil.disk_usage(os.path.dirname(fn)).free < expect + HEADROOM:
            raise ValueError(_('srv.cut_no_space'))
        return {'marks': m, 'fn': fn, 'parts': parts, 'want': want, 'size': size, 'expect': expect}

    def write(self, uuid, pl, path, stop, check=None, progress=None):
        """Die Teile ohne Neukodieren nacheinander in path schreiben. Läuft eine Aufnahme, höchstens THROTTLE Byte/s
        – die Aufnahmeplatte (oft NTFS über FUSE) kennt keine Platten-Priorität. check(): alle paar Sekunden
        gefragt, True = abbrechen. Gibt False zurück, wenn abgebrochen."""
        offset, done, last, rec, joints = 0.0, 0, 0.0, False, []
        with open(path, 'wb') as out:
            for a, b in pl['parts']:
                joints.append(done)
                p = subprocess.Popen(['ionice', '-c', '3'] + part_cmd(pl['fn'], a, b, offset, nice=19),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                with self.lock:
                    if self.running and self.running[0] == uuid:
                        self.running = (uuid, p, stop)
                try:
                    t0 = time.time()
                    while True:
                        chunk = p.stdout.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done)
                        if time.time() - last > 5:  # nicht bei jedem MB TVHeadend fragen
                            last = time.time()
                            if stop.is_set() or (check and check()):
                                return False
                            try:
                                rec = bool(running_recordings(self.app.tvh))
                            except OSError:
                                rec = False
                            t0, done0 = time.time(), done
                        if rec:  # gebremst: so lange warten, bis die Rate stimmt
                            ahead = (done - done0) / THROTTLE - (time.time() - t0)
                            if ahead > 0:
                                time.sleep(ahead)
                    p.wait()
                    if p.returncode:
                        raise ValueError(_('srv.cut_failed'))
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.wait()
                offset += b - a
        for at in joints[1:]:  # sonst kann das Bild nach einem Übergang bis zu 2½ s stehen bleiben
            try:
                joins.smooth(path, at)
            except (IndexError, ValueError):  # unerwarteter Aufbau: der Schnitt selbst ist trotzdem in Ordnung
                pass
        got = probe(path)[0]
        if abs(got - pl['want']) > max(TOLERANCE, pl['want'] * 0.002):
            raise ValueError(_('srv.cut_length', got=round(got), want=round(pl['want'])))
        return True

    def install(self, uuid, pl, path, keep, title=''):
        """Fertige geschnittene Datei an die Stelle der Aufnahme setzen (Original wahlweise daneben behalten).
        Absturzsicher: Bis zum Umschalten bleibt das Original unberührt; umgeschaltet wird mit einem einzigen
        Umbenennen (os.replace). Davor steht ein Vermerk in STATE – nach einem Neustart führt resume() einen
        halb erledigten Austausch zu Ende, statt die schon geschnittene Datei mit den alten Marken neu zu schneiden."""
        if getattr(self.app, 'learn', None):
            self.app.learn.wait(uuid)  # erst die Marken an der alten Datei merken
        fn = pl['fn']
        base, ext = os.path.splitext(fn)
        dst = fn if ext.lower() == '.ts' else base + '.ts'
        if dst != fn and os.path.exists(dst):
            raise ValueError(_('srv.cut_failed'))  # würde eine andere Datei überschreiben
        fsync_path(path)
        src, copied = path, None
        if os.stat(path).st_dev != os.stat(os.path.dirname(dst)).st_dev:
            # andere Platte (Vorbereitung für „Sofort ersetzen“): erst daneben kopieren, dann nur noch umbenennen
            src = copied = tmp_path(dst)
            shutil.copyfile(path, copied)
            fsync_path(copied)
        orig, made = None, False
        try:
            if keep:  # zweiter Name derselben Datei – fn bleibt, TVHeadend sieht keine Verschiebung
                orig, made = keep_name(fn)
                if made:
                    os.link(fn, orig)
            rec = {'uuid': uuid, 'fn': fn, 'dst': dst, 'tmp': src, 'orig': orig, 'made': made,
                   'ino': os.stat(fn).st_ino, 'want': pl['want'], 'size': pl['size'], 'title': title,
                   'front': pl.get('front'), 'times': pl.get('times')}  # Anfang davorgesetzt (timeshift.py)
            with self.lock:
                self.state['install'] = rec
                self.save()
            os.replace(src, dst)  # umgeschaltet
        except BaseException:
            if made and os.path.exists(orig):
                os.remove(orig)
            if copied and os.path.exists(copied):
                os.remove(copied)
            with self.lock:
                if self.state.pop('install', None):
                    self.save()
            raise
        fsync_path(os.path.dirname(dst))
        return self.finish(rec)

    def finish(self, rec):
        """Nach dem Umschalten: TVHeadend auf die neue Datei, altes Original weg (außer behalten), Marken,
        Werbung und Gesehen-Status zurück, neue Länge, Auftrag erledigt. Auch nach einem Neustart (resume)."""
        uuid, fn, dst = rec['uuid'], rec['fn'], rec['dst']
        if not rec.get('new'):
            # TVHeadend beobachtet den Ordner (inotify) und könnte einer Umbenennung folgen – der Eintrag muss aber
            # auf die geschnittene Datei zeigen. Kurz warten, nachsehen und notfalls umstellen.
            for _i in range(5):
                time.sleep(1)
                cur = entry_info(self.app.tvh, uuid).get('filename')
                if cur == dst:
                    break
                file_moved(self.app.tvh, cur, dst)
            if dst != fn and os.path.exists(fn):
                os.remove(fn)  # erst jetzt: der Eintrag zeigt auf die neue Datei, behalten ist per Link
            if rec.get('front') and 'marks' not in rec:
                rec['marks'] = self.app.marks.get(uuid)
                with self.lock:
                    self.save()
            self.after(uuid)
        keyindex.build_async(dst)  # I-Bild-Verzeichnis für die geschnittene Datei
        res = {'ok': True, 'saved': rec['size'] - os.path.getsize(dst), 'kept': rec['want']}
        if rec.get('new'):
            res['uuid'] = rec['new']
        else:
            try:
                new = self.set_length(uuid, rec['want'], playcount=0, times=rec.get('times'))
                if new:
                    res['uuid'] = rec['new'] = new
                    with self.lock:
                        self.save()  # der alte Eintrag ist weg – beim Fortsetzen den neuen nehmen
            except (OSError, ValueError) as e:
                res['length_error'] = str(e)
        if rec.get('front'):  # nichts geschnitten: eigene Marken rücken mit, die Werbung wird neu gesucht
            m = rec.get('marks')
            if m:
                move = lambda v: None if v is None else v + rec['front']  # noqa: E731
                self.app.marks.save(res.get('uuid') or uuid, {'start': move(m.get('start')), 'end': move(m.get('end')),
                                                              'ads': [[move(a), move(b)] for a, b in m['ads']]})
            with self.lock:
                self.state.pop('install', None)
                self.save()
            return res
        ads = getattr(self.app, 'ads', None)
        if ads:  # die Werbung ist herausgeschnitten – nicht automatisch neu untersuchen (auf Wunsch geht es)
            ads.cut_done(res.get('uuid') or uuid, rec['want'])
        with self.lock:
            self.state['queue'] = [q for q in self.state['queue'] if q['uuid'] != uuid]
            # mit neuer Länge neu angelegt: der Eintrag hat jetzt eine andere uuid
            self.state['done'][res.get('uuid') or uuid] = dict(res, at=int(time.time()), title=rec.get('title'))
            self.state.pop('install', None)
            self.save()
        return res

    def resume(self):
        """Nach einem Absturz oder Neustart mitten im Einsetzen: noch nicht umgeschaltet → zurück, das Original ist
        unberührt und der Auftrag bleibt in der Warteschlange; schon umgeschaltet → zu Ende führen (nicht neu
        schneiden – die Marken passen zur neuen Datei nicht mehr)."""
        with self.lock:
            rec = self.state.get('install')
            if not rec or self.running:
                return
        try:
            switched = os.stat(rec['dst']).st_ino != rec['ino']
        except FileNotFoundError:
            switched = False
        if not switched:
            orig, tmp = rec.get('orig'), rec.get('tmp')
            if rec.get('made') and orig and os.path.exists(orig):
                os.remove(orig)  # nur der zweite Name des Originals – beim nächsten Schnitt wieder angelegt
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
            with self.lock:
                self.state.pop('install', None)
                self.save()
            print('Schnitt vor dem Umschalten unterbrochen, Original unverändert: %s' % rec['fn'], flush=True)
            return
        try:
            res = self.finish(rec)
        except (OSError, ValueError) as e:  # z. B. TVHeadend noch nicht bereit – beim nächsten Takt wieder
            print('Schnitt nach Neustart abschließen: %s' % e, flush=True)
            return
        print('Schnitt nach Neustart abgeschlossen: %s' % rec['dst'], flush=True)
        jobs = getattr(self.app, 'jobs', None)
        if jobs:
            jobs.notify(_('srv.n_cut_done', t=rec.get('title') or ''), _('srv.n_cut_saved', mb=round(
                res.get('saved', 0) / 1048576)), 'scissors', 2)

    def fix_lengths(self):
        """Für schon geschnittene Aufnahmen (vor dieser Funktion) die Länge in TVHeadend nachtragen."""
        fixed, failed = [], []
        with self.lock:
            done = dict(self.state['done'])
        for uuid, d in done.items():
            if not d.get('ok') or not d.get('kept'):
                continue
            try:
                new = self.set_length(uuid, d['kept'])
            except (OSError, ValueError) as e:
                failed.append({'title': d.get('title'), 'error': str(e)})
                continue
            if new:
                with self.lock:
                    self.state['done'][new] = dict(self.state['done'].pop(uuid, d), uuid=new)
                    self.save()
                fixed.append(d.get('title'))
        return {'fixed': fixed, 'failed': failed}

    def fix_episodes(self):
        """Einmalig: Bis Version 1.9 ging beim Schneiden Staffel/Folge verloren – aus dem Programmarchiv nachtragen
        (nur, wo das Feld leer ist)."""
        if self.state.get('episodes_fixed'):
            return
        for uuid in list(self.state['done']):
            try:
                e = entry_info(self.app.tvh, uuid)
            except ValueError:  # inzwischen gelöscht
                continue
            ev = self.app.archive.at(e.get('channel') or '', e.get('start') or 0) or {}
            if ev.get('episodeOnscreen') and not e.get('episode_disp') and ev.get('title') == e.get('disp_title'):
                self.app.tvh.call('idnode/save', node=json.dumps(
                    {'uuid': uuid, 'episode_disp': episode_text(ev['episodeOnscreen'])}))
        with self.lock:
            self.state['episodes_fixed'] = True
            self.save()

    def set_length(self, uuid, seconds, playcount=None, times=None):
        """Die neue Länge in TVHeadend eintragen, damit Kodi & Co. sie anzeigen. Bei einer fertigen Aufnahme lässt
        TVHeadend Beginn und Ende nicht mehr ändern – der Eintrag wird deshalb mit denselben Angaben und der neuen
        Länge neu angelegt. Damit TVHeadend beim Löschen des alten Eintrags die Datei nicht mitlöscht, zeigt dieser
        vorher auf einen zweiten Namen (harter Link) derselben Datei; gelöscht wird nur dieser Name.
        times: auch Beginn, Ende und Vor-/Nachlauf ersetzen (start, stop, start_extra, stop_extra).
        playcount: „angesehen“ für den neuen Eintrag (None = vom alten übernehmen).
        Gibt die neue uuid zurück (oder None, wenn die Länge schon passt)."""
        e = entry_info(self.app.tvh, uuid)
        fn, start = e.get('filename'), int(e.get('start') or 0)
        # Kodi zeigt die Zeit samt Vor- und Nachlauf (start_real … stop_real) – auch die muss passen
        span = int(e.get('stop_real') or e.get('stop') or 0) - int(e.get('start_real') or start)
        if not file_exists(fn) or not times and (abs((int(e.get('stop') or 0) - start) - seconds) < 30 and abs(span - seconds) < 90):
            return None
        alias = os.path.join(os.path.dirname(fn), '.tvha-alt-%s%s' % (uuid, os.path.splitext(fn)[1]))
        os.link(fn, alias)
        try:
            file_moved(self.app.tvh, fn, alias)
            if entry_info(self.app.tvh, uuid).get('filename') != alias:
                raise ValueError(_('srv.cut_relink'))
            conf = copy_conf(self.app.tvh, uuid, e)
            # Vor-/Nachlauf: 0 hieße „Standard aus den Einstellungen“ – ein negativer Wert gilt dagegen als gesetzt
            # und wird auf 0 begrenzt (TVHeadend dvr_entry_get_extra_time_pre/post)
            if playcount == 0:
                conf.pop('watched', None)
            conf.update(enabled=True, start=start, stop=start + int(round(seconds)), start_extra=NO_EXTRA,
                        stop_extra=NO_EXTRA,
                        # die Aufnahmezeiten der Datei passen nach dem Schnitt nicht mehr, die Spuren schon
                        files=[dict(file_details(self.app.tvh, uuid, times=False), filename=fn)])
            conf.update(times or {})
            new = create_copy(self.app.tvh, conf, uuid)
            if not new:
                raise ValueError(_('srv.cut_relink'))
        except Exception:
            try:  # alles zurück: der alte Eintrag zeigt wieder auf die Datei
                file_moved(self.app.tvh, alias, fn)
            finally:
                os.remove(alias)
            raise
        pc = (e.get('playcount') or 0) if playcount is None else playcount
        self.app.tvh.call('idnode/save', node=json.dumps({'uuid': new, 'playcount': pc, 'playposition': 0}))
        self.app.tvh.call('idnode/delete', uuid=uuid)  # löscht nur den zweiten Namen
        for _i in range(10):
            if not os.path.exists(alias):
                break
            time.sleep(0.5)
        if os.path.exists(alias):
            os.remove(alias)
        return new

    def cut(self, uuid, keep, stop, title=''):
        """Im Hintergrund schneiden; None = abgebrochen, weil etwas los war (später neu), sonst {'ok': …}."""
        pl = self.plan(uuid)
        tmp = tmp_path(pl['fn'])
        self.prog = {'at': time.time(), 'done': 0, 'expect': pl['expect']}  # für den Status (progress)
        try:
            if not self.write(uuid, pl, tmp, stop, check=lambda: self.idle_reason() not in (None, 'ads'),
                              progress=lambda n: self.prog.update(done=n)):
                return None
            return self.install(uuid, pl, tmp, keep, title)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    # ---------- Sofort vorbereiten (Download, Original ersetzen) ----------
    # Die geschnittene Fassung entsteht als Datei in einem versteckten Ordner auf der Aufnahmeplatte – danach lädt
    # sie der Browser wie jede Datei (Größe bekannt, fortsetzbar) oder sie ersetzt die Aufnahme. Sie gilt nur,
    # solange die Marken gleich sind, und wird nach PREP_KEEP Sekunden gelöscht.
    def prep_dir(self, fn):
        recdir = self.app.recdir or os.path.dirname(fn)
        return os.path.join(recdir, PREP_DIRNAME)

    def prepare(self, uuid):
        pl = self.plan(uuid, auto=True)  # ohne eigene Marken: nach erkannter Werbung und Vor-/Nachlauf
        key = json.dumps(pl['marks'], sort_keys=True)
        with self.lock:
            p = self.prep.get(uuid)
            if p and p['key'] == key and p['state'] in ('running', 'ready') and (
                    p['state'] == 'running' or os.path.isfile(p['path'])):
                return self.prep_status(uuid)
            if p and p['state'] == 'running':
                p['stop'].set()
            os.makedirs(self.prep_dir(pl['fn']), exist_ok=True)
            p = self.prep[uuid] = {'key': key, 'state': 'running', 'done': 0, 'expect': pl['expect'],
                                   'auto': not self.app.marks.get(uuid),
                                   'path': os.path.join(self.prep_dir(pl['fn']), uuid + '.ts'), 'at': time.time(),
                                   'stop': threading.Event(), 'plan': pl}
        threading.Thread(target=self.prep_work, args=(uuid, p), daemon=True).start()
        return self.prep_status(uuid)

    def prep_work(self, uuid, p):
        try:
            ok = self.write(uuid, p['plan'], p['path'], p['stop'], progress=lambda n: p.update(done=n))
            p.update(state='ready' if ok else 'cancelled', at=time.time())
        except Exception as e:  # auch Unerwartetes festhalten – sonst bliebe der Zustand ewig „running“
            p.update(state='failed', error=str(e), at=time.time())
        if p['state'] != 'ready' and os.path.exists(p['path']):
            os.remove(p['path'])

    def prep_status(self, uuid):
        p = self.prep.get(uuid)
        if not p:
            return {'state': None}
        size = os.path.getsize(p['path']) if p['state'] == 'ready' and os.path.isfile(p['path']) else 0
        return {'state': p['state'], 'pct': min(99, round(p['done'] / max(1, p['expect']) * 100))
                if p['state'] == 'running' else 100, 'size': size, 'error': p.get('error')}

    def prepared(self, uuid):
        """Pfad der fertigen geschnittenen Fassung, wenn sie zu den aktuellen Marken passt – sonst None. Ohne
        gespeicherte Marken gilt eine nach der erkannten Werbung erzeugte Fassung (auto_marks)."""
        p = self.prep.get(uuid)
        m = self.app.marks.get(uuid)
        ok = p['key'] == json.dumps(m, sort_keys=True) if p and m else bool(p and p.get('auto'))
        if ok and p['state'] == 'ready' and os.path.isfile(p['path']):
            p['at'] = time.time()  # wer sie gerade lädt, soll sie behalten
            return p['path']
        return None

    def apply(self, uuid, keep):
        """Original sofort durch die vorbereitete Fassung ersetzen – nur mit eigenen Marken, nie nach der
        ungeprüften automatischen Erkennung."""
        path = self.prepared(uuid) if self.app.marks.get(uuid) else None
        if not path:
            raise ValueError(_('srv.cut_not_prepared'))
        p = self.prep.pop(uuid)
        with self.lock:
            self.state['queue'] = [q for q in self.state['queue'] if q['uuid'] != uuid]
        title = entry_info(self.app.tvh, uuid).get('disp_title') or ''
        try:
            return self.install(uuid, p['plan'], path, keep, title)
        finally:
            if os.path.exists(path):  # nur, wenn sie auf eine andere Platte kopiert wurde
                os.remove(path)

    def cleanup(self):
        """Vorbereitete Fassungen nach PREP_KEEP Sekunden löschen; beim ersten Aufruf nach dem Start auch Reste,
        die ein Neustart mitten im Schneiden hinterlassen hat."""
        if (not self.swept and not self.running and not self.prep and not self.state.get('install')
                and self.app.recdir):  # mit Vermerk erst resume(): die Dateien darin werden noch gebraucht
            self.swept = True
            for f in leftovers(self.app.recdir):
                try:
                    os.remove(f)
                    print('Rest eines abgebrochenen Schnitts gelöscht: %s' % f, flush=True)
                except OSError:
                    pass
        for uuid, p in list(self.prep.items()):
            if p['state'] != 'running' and time.time() - p['at'] > PREP_KEEP:
                self.prep.pop(uuid, None)
                if os.path.exists(p['path']):
                    os.remove(p['path'])

    def after(self, uuid):
        """Marken, erkannte Werbung und Gesehen-Status (angesehen, Wiedergabeposition) gehören zur alten Datei –
        weg damit."""
        self.app.marks.delete(uuid)
        ads = getattr(self.app, 'ads', None)
        if ads:
            ads.forget(uuid)
        try:
            self.app.tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'playcount': 0, 'playposition': 0}))
        except OSError:
            pass

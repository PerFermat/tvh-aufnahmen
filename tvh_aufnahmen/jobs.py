"""Hintergrundaufgaben: nächtliche Sicherung und Benachrichtigungen per ntfy.
Beide laufen in einem eigenen Thread und prüfen jede Minute, ob etwas zu tun ist."""
import glob
import json
import os
import re
import threading
import time
import urllib.request

from . import cable, settings_backup
from .backup import write_backup
from .epg_archive import archive_upcoming
from .i18n import _
from .state import disk_info
from .transfer import export_all
from .tvh import skipped

STATE = os.path.expanduser('~/.cache/tvh-aufnahmen/jobs.json')
ARCHIVE_COPY = 'epg-archiv.sqlite'  # Kopie des EPG-Archivs im Sicherungsordner, jede Nacht ersetzt
BACKUP_NAME = re.compile(r'^tvheadend-sicherung-\d{4}-\d{2}-\d{2}\.tar\.gz$|^tvh-export-\d{4}-\d{2}-\d{2}\.json$'
                         r'|^tvh-aufnahmen-einstellungen-\d{4}-\d{2}-\d{2}\.json$')
LOW_DISK = 0.10  # Warnung unter 10 % frei
REMIND_LEAD = 5  # Minuten vor Beginn einer vorgemerkten Sendung
RECS_EVERY = 180  # Sekunden: so oft nach fertigen/fehlgeschlagenen Aufnahmen sehen (ntfy) …
RECS_FALLBACK = 3600  # … bzw. so selten, wenn TVHeadend Änderungen selbst meldet


def default_backup_dir(recdir):
    """Neben dem Aufnahmeordner: in einen vorhandenen Ordner „Backup“, sonst eigener Ordner."""
    base = os.path.dirname((recdir or '').rstrip('/'))
    if not base:
        return ''
    if os.path.isdir(os.path.join(base, 'Backup')):
        return os.path.join(base, 'Backup', 'tvheadend-sicherungen')
    return os.path.join(base, 'tvheadend-sicherungen')


class Jobs:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        # Zustand (Erinnerungen, gemeldete Aufnahmen, Favoriten-Treffer …) ändern Hintergrund- und Anfrage-Threads
        self.state_lock = threading.RLock()
        try:
            with open(STATE) as f:
                self.state = json.load(f)
        except (OSError, ValueError):
            self.state = {}
        threading.Thread(target=self.loop, daemon=True).start()

    # ---------- Einstellungen ----------
    def settings(self):
        cfg = self.app.cfg
        b = dict({'enabled': True, 'dir': default_backup_dir(cfg.get('recdir')), 'hour': 3, 'minute': 30, 'keep': 14},
                 **(cfg.get('autobackup') or {}))
        n = dict({'url': '', 'done': True, 'failed': True, 'disk': True, 'link': ''}, **(cfg.get('notify') or {}))
        copy = os.path.join(b['dir'], ARCHIVE_COPY) if b['dir'] else ''
        archive_copy = ({'size': os.path.getsize(copy), 'mtime': int(os.path.getmtime(copy))}
                        if copy and os.path.isfile(copy) else None)
        return {'autobackup': b, 'notify': n, 'state': self.state, 'backups': self.backups(b['dir']),
                'archive_copy': archive_copy, 'settings_files': settings_backup.saved_files(b['dir'])}

    def restore_settings(self, req):
        """Einstellungen der Oberfläche zurückspielen: aus einer Datei im Sicherungsordner oder hochgeladen."""
        if req.get('name'):
            return settings_backup.restore_from_folder(self.app, self.settings()['autobackup']['dir'], req['name'])
        return settings_backup.restore_settings(self.app, req.get('data'))

    def restore_archive(self):
        """Fehlende Sendungen aus der Kopie im Sicherungsordner ins EPG-Archiv übernehmen."""
        b = self.settings()['autobackup']
        added = self.app.archive.merge_from(os.path.join(b['dir'], ARCHIVE_COPY))
        return {'added': added, 'archive': self.app.archive.stats()}

    def update(self, req):
        b, n = req.get('autobackup') or {}, req.get('notify') or {}
        new_b = {'enabled': bool(b.get('enabled')), 'dir': (b.get('dir') or '').strip(),
                 'hour': int(b.get('hour', 3)) % 24, 'minute': int(b.get('minute', 30)) % 60,
                 'keep': max(1, min(365, int(b.get('keep', 14))))}
        if new_b['enabled'] and not new_b['dir']:
            raise ValueError(_('srv.need_backup_dir'))
        if new_b['dir']:
            new_b['dir'] = os.path.abspath(os.path.expanduser(new_b['dir']))
            os.makedirs(new_b['dir'], exist_ok=True)
        url = (n.get('url') or '').strip()
        if url and not re.match(r'https?://[^/\s]+/\S+$', url):
            raise ValueError(_('srv.ntfy_url'))
        link = (n.get('link') or '').strip().rstrip('/')
        if link and not re.match(r'https?://[^/\s]+(/\S*)?$', link):
            raise ValueError(_('srv.link_url'))
        self.app.change(autobackup=new_b,
                        notify=dict((self.app.cfg.get('notify') or {}),  # weitere Schalter (z. B. Serien) bleiben
                                    url=url, done=bool(n.get('done')), failed=bool(n.get('failed')),
                                    disk=bool(n.get('disk')), link=link))
        return self.settings()

    def save_state(self):
        with self.state_lock:
            os.makedirs(os.path.dirname(STATE), exist_ok=True)
            tmp = STATE + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(self.state, f)
            os.replace(tmp, STATE)

    # ---------- Sicherung ----------
    @staticmethod
    def backups(folder):
        if not folder or not os.path.isdir(folder):
            return []
        files = [f for f in os.listdir(folder) if BACKUP_NAME.match(f)]
        return sorted(({'name': f, 'size': os.path.getsize(os.path.join(folder, f)),
                        'mtime': int(os.path.getmtime(os.path.join(folder, f)))} for f in files),
                      key=lambda x: x['name'], reverse=True)

    def run_backup(self):
        """Komplettsicherung und JSON-Export in den Sicherungsordner, alte darüber hinaus löschen."""
        b = self.settings()['autobackup']
        if not b['dir']:
            raise ValueError(_('srv.no_backup_dir'))
        if not self.lock.acquire(blocking=False):
            raise ValueError(_('srv.backup_running'))
        try:
            os.makedirs(b['dir'], exist_ok=True)
            day = time.strftime('%Y-%m-%d')
            app = self.app
            tar = os.path.join(b['dir'], 'tvheadend-sicherung-%s.tar.gz' % day)
            info = {'tvh_version': app.tvh.call('serverinfo').get('sw_version'),
                    'created': time.strftime('%Y-%m-%d %H:%M'),
                    'tvhconf': app.tvhconf, 'recdir': app.cfg.get('recdir') or ''}
            with open(tar + '.tmp', 'wb') as f:
                write_backup(app.tvhconf, f, info, with_epg=False)
            os.replace(tar + '.tmp', tar)
            js = os.path.join(b['dir'], 'tvh-export-%s.json' % day)
            with open(js + '.tmp', 'w') as f:
                json.dump(export_all(app.tvh, app.recdir), f, ensure_ascii=False)
            os.replace(js + '.tmp', js)
            settings_backup.write_settings(app.cfg, b['dir'], day)  # Favoriten usw. – liegen nicht bei TVHeadend
            for pattern in ('tvheadend-sicherung-*.tar.gz', 'tvh-export-*.json', 'tvh-aufnahmen-einstellungen-*.json'):
                for old in sorted(glob.glob(os.path.join(b['dir'], pattern)), reverse=True)[b['keep']:]:
                    if BACKUP_NAME.match(os.path.basename(old)):
                        os.remove(old)
            self.state['backup'] = {'ts': int(time.time()), 'ok': True, 'file': os.path.basename(tar),
                                    'size': os.path.getsize(tar)}
            # EPG-Archiv: nur eine Kopie (wird mit der Zeit groß), jede Nacht ersetzt
            self.state['backup']['archive'] = app.archive.backup_to(os.path.join(b['dir'], ARCHIVE_COPY))
            return self.state['backup']
        except Exception as e:
            self.state['backup'] = {'ts': int(time.time()), 'ok': False, 'error': str(e)}
            self.notify(_('srv.n_backup_failed'), str(e), 'warning', 4)
            raise
        finally:
            self.save_state()
            self.lock.release()

    # ---------- Benachrichtigungen ----------
    def notify(self, title, text, tags='', priority=3, url=None, click=None):
        """Nachricht an ntfy. Als JSON an die Server-Adresse, weil Umlaute in HTTP-Kopfzeilen nicht gehen.
        click: Stelle in der Oberfläche (z. B. „#rec/free“), die ein Tippen auf die Nachricht öffnet – nur, wenn
        unter „link“ die Adresse der Oberfläche eingetragen ist."""
        n = self.settings()['notify']
        url = url or n['url']
        if not url:
            return False
        server, topic = url.rstrip('/').rsplit('/', 1)
        msg = {'topic': topic, 'title': title, 'message': text, 'priority': priority,
               'tags': [t for t in tags.split(',') if t]}
        if click and n.get('link'):
            msg['click'] = n['link'] + '/' + click
        body = json.dumps(msg).encode()
        req = urllib.request.Request(server, data=body, headers={'Content-Type': 'application/json',
                                                                 'User-Agent': 'tvh-aufnahmen'})
        with urllib.request.urlopen(req, timeout=15):
            return True

    def check_recordings(self):
        n = self.settings()['notify']
        if not n['url'] or not (n['done'] or n['failed']):
            return
        # Jede Abfrage holt die ganze Aufnahmeliste (Last bei TVHeadend und hier). Meldet TVHeadend Änderungen an
        # Aufnahmen selbst (tvh_events), nur dann nachsehen (und stündlich zur Sicherheit), sonst alle paar Minuten
        events = getattr(self.app, 'events', None)
        since = time.time() - getattr(self, 'recs_checked', 0)
        if events and events.alive:
            if not events.dvr_changed.is_set() and since < RECS_FALLBACK:
                return
            events.dvr_changed.clear()
        elif since < RECS_EVERY:
            return
        self.recs_checked = time.time()
        tvh = self.app.tvh
        recent = time.time() - 2 * 86400
        with self.state_lock:
            seen = set(self.state.get('notified', []))
        first = 'notified' not in self.state  # beim ersten Mal nur merken, nicht alles Alte melden
        fresh = []
        for grid, ok in (('grid_finished', True), ('grid_failed', False)):
            for e in tvh.call('dvr/entry/' + grid, limit=100000).get('entries', []):
                if (e.get('stop') or 0) < recent or e['uuid'] in seen:
                    continue
                seen.add(e['uuid'])
                if skipped(e):  # bewusst übersprungen – nicht als „fehlgeschlagen“ melden
                    continue
                ok_real = ok and not e.get('errorcode')
                if not first and ((ok_real and n['done']) or (not ok_real and n['failed'])):
                    fresh.append((e, ok_real))
        for e, ok in fresh:
            title = _('srv.n_done' if ok else 'srv.n_failed', t=e.get('disp_title') or '')
            text = '%s · %s' % (e.get('channelname') or '',
                                time.strftime(_('srv.n_date'), time.localtime(e.get('start') or 0)))
            if not ok:
                text += '\n' + (e.get('status') or _('srv.n_error'))
            self.notify(title, text, 'white_check_mark' if ok else 'warning', 3 if ok else 4, click='#rec')
        with self.state_lock:
            self.state['notified'] = sorted(seen)[-2000:]
            self.save_state()

    def check_disk(self):
        n = self.settings()['notify']
        if not n['url'] or not n['disk'] or self.state.get('disk_warned') == time.strftime('%Y-%m-%d'):
            return
        d = disk_info(self.app.recdir)
        if d['free'] < d['total'] * LOW_DISK:
            self.notify(_('srv.n_disk'), _('srv.n_disk_text', gb='%.0f' % (d['free'] / 1e9),
                                           pct='%.0f' % (d['free'] / d['total'] * 100)),
                        'floppy_disk', 4, click='#rec/free')
            self.state['disk_warned'] = time.strftime('%Y-%m-%d')
            self.save_state()

    # ---------- Erinnerungen ----------
    def reminder_list(self):
        return {'reminders': sorted(self.state.get('reminders', []), key=lambda r: r['start'])}

    def remind(self, event_id, on):
        """Erinnerung an eine Sendung (per ntfy, REMIND_LEAD Minuten vorher) setzen oder entfernen."""
        new = None
        if on:
            if not self.settings()['notify']['url']:
                raise ValueError(_('srv.need_ntfy'))
            ev = (self.app.tvh.call('epg/events/load', eventId=int(event_id)).get('entries') or [None])[0]
            if not ev:
                raise ValueError(_('srv.event_not_found'))
            new = {'eventId': ev['eventId'], 'title': ev.get('title') or '', 'channel': ev.get('channelName') or '',
                   'channelUuid': ev.get('channelUuid'), 'start': ev['start'], 'stop': ev['stop']}
        with self.state_lock:
            rs = [r for r in self.state.get('reminders', []) if r['eventId'] != int(event_id)]
            self.state['reminders'] = rs + ([new] if new else [])
            self.save_state()
        return self.reminder_list()

    def check_cable(self):
        """Läuft ein Frequenz-Suchlauf (Kabel), nach dem Stand sehen – am Ende räumt er dabei selbst auf."""
        st = cable.load_state()
        if st and not st.get('finished'):
            cable.status(self.app.tvh)

    def check_favorites(self):
        """Treffer der Favoriten aktuell halten, automatisch aufnehmen (favorites.auto_record) und neue mit ntfy
        melden (siehe favorites.check_new): nach gemeldeten Programmänderungen mit neuen Treffern, nach jedem
        kompletten Abruf und nach dem Speichern eines Favoriten mit „aufnehmen“ – ohne Meldungen von TVHeadend im Takt
        „stündlich“ außerdem jede Stunde (dort lädt warm nur bei Nutzung)."""
        fav = getattr(self.app, 'favorites', None)
        if not fav:
            return
        fresh = fav.apply_pending()  # gemeldete Programmänderungen einarbeiten (nur die geänderten Sendungen)
        fav.warm()
        hourly = not fav.live and fav.refresh_cfg()[0] == 1 and time.time() - getattr(self, 'fav_at', 0) >= 3600
        if fresh or hourly or fav.rec_due or (fav.loaded and fav.loaded != getattr(self, 'fav_loaded', None)):
            self.fav_at = time.time()
            fav.auto_record(self)  # Favoriten mit „automatisch aufnehmen“ (ohne solche: nichts zu tun)
            if self.settings()['notify']['url']:
                fav.check_new(self)
            self.fav_loaded = fav.loaded

    def check_reminders(self):
        with self.state_lock:
            self._check_reminders()

    def _check_reminders(self):
        now = time.time()
        rs, changed = [], False
        for r in self.state.get('reminders', []):
            if r['stop'] < now:  # vorbei (z. B. weil der Rechner aus war) – ohne Nachricht verwerfen
                changed = True
                continue
            if now >= r['start'] - REMIND_LEAD * 60:
                self.notify(_('srv.n_remind', t=r['title'], time=time.strftime('%H:%M', time.localtime(r['start']))),
                            r['channel'], 'bell', 4, click='#play/' + (r.get('channelUuid') or ''))
                changed = True
                continue
            rs.append(r)
        if changed:
            self.state['reminders'] = rs
            self.save_state()

    # ---------- Takt ----------
    def loop(self):
        while True:
            time.sleep(60)
            for step in (self.check_cable, self.check_reminders, self.check_favorites, self.sample_reception, self.sample_power,
                         self.join_timeshift, self.find_ads, self.cut_recordings, self.archive_epg, self.maybe_backup, self.check_recordings,
                         self.check_disk, self.check_update):
                try:
                    step()
                except Exception as e:  # ein Fehler darf die anderen Aufgaben nicht stoppen
                    print('Hintergrundaufgabe %s: %s' % (step.__name__, e))

    def check_update(self):
        updater = getattr(self.app, 'updater', None)
        if updater:
            updater.maybe_check()

    def cut_recordings(self):
        cutter = getattr(self.app, 'cutter', None)
        if cutter:
            cutter.step()

    def join_timeshift(self):
        ts = getattr(self.app, 'timeshift', None)
        if ts:
            ts.step()

    def find_ads(self):
        ads = getattr(self.app, 'ads', None)
        if ads:
            ads.step()

    def sample_power(self):
        power = getattr(self.app, 'power', None)
        if power:
            power.sample()

    def sample_reception(self):
        reception = getattr(self.app, 'reception', None)
        if reception:
            reception.sample(self.app.tvh)

    def archive_epg(self):
        """Alle 10 Minuten laufende und bald beginnende Sendungen archivieren (siehe epg_archive)."""
        if time.time() - getattr(self, 'archived_at', 0) >= 600:
            archive_upcoming(self.app.tvh, self.app.archive)
            self.archived_at = time.time()

    def maybe_backup(self):
        b = self.settings()['autobackup']
        now = time.localtime()
        last = time.strftime('%Y-%m-%d', time.localtime((self.state.get('backup') or {}).get('ts', 0)))
        if (b['enabled'] and b['dir'] and (now.tm_hour, now.tm_min) >= (b['hour'], b['minute'])
                and last != time.strftime('%Y-%m-%d', now)):
            self.run_backup()

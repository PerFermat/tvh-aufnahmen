"""HTTP-Server: liefert die Oberfläche aus und bietet die JSON-API an."""
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler

from . import i18n
from .autorec import autorec_delete, autorec_load, autorec_preview, autorec_save, autorecs, class_form
from .backup import check_password, restore, write_backup
from .channels import channel_list, channel_numbers, tag_create, tag_delete, tag_list, tag_toggle
from .epg import check_uuid, epg_day, epg_search, event_detail, poster_status, repeats
from .files import file_exists
from .i18n import _
from .live import channel_icon, channel_playlist, live_channels, qualities
from .player import live_check, live_source, recording_source, stream as player_stream, subtitles, tuners_busy
from .recordings import do_delete, do_edit, do_import, do_move, do_remove, replace_file, set_playpos
from .scan import scan_add, scan_cancel, scan_delete, scan_result, scan_start, scan_status
from .schedule import (alternatives, move_recording, record_event, record_manual, upcoming, upcoming_cancel,
                       upcoming_enable, upcoming_load, upcoming_save)
from .state import build_state
from .status import status
from .thumbs import thumbnail
from .transfer import export_all, plan_import
from .tvh import entry_info

OPEN_PATHS = {'/api/login', '/api/logout', '/api/me'}  # ohne Anmeldung erreichbar
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
COMPRESSIBLE = re.compile(r'(application/json|text/|application/javascript|image/svg)')
STATIC_CACHE = {}  # Pfad → (ETag, Inhalt, gepackt)
STATIC_TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
                '.js': 'text/javascript; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml',
                '.webmanifest': 'application/manifest+json'}


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def send(self, code, body, ctype='application/json; charset=utf-8', headers=None, packed=None):
            """Antwort senden; Text (JSON, JS, CSS, HTML) gepackt, wenn der Browser gzip versteht – das Programm eines
            Tages schrumpft so von gut 3 auf unter 1 MB, was vor allem von unterwegs und am Handy zählt."""
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            if len(data) > 1400 and COMPRESSIBLE.match(ctype) and 'gzip' in (self.headers.get('Accept-Encoding') or ''):
                data = packed or gzip.compress(data, 5)
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Vary', 'Accept-Encoding')
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def lang(self):
            """Sprache dieser Anfrage (Cookie „lang“, sonst Browser) für Meldungen setzen."""
            m = re.search(r'(?:^|;\s*)lang=([\w-]+)', self.headers.get('Cookie') or '')
            code = i18n.pick(m.group(1) if m else '', self.headers.get('Accept-Language') or '')
            i18n.set_lang(code)
            return code

        def run(self, fn):
            try:
                result = fn()
                if result is not None:
                    self.send(200, result)
            except urllib.error.HTTPError as e:
                self.send(502, {'error': _('srv.tvh_http', code=e.code, reason=e.reason)})
            except urllib.error.URLError as e:
                self.send(502, {'error': _('srv.tvh_unreachable', reason=e.reason)})
            except (ValueError, KeyError, OSError) as e:
                self.close_connection = True  # evtl. ungelesener Upload
                self.send(400, {'error': str(e)})

        def static(self, name):
            path = os.path.join(STATIC_DIR, name)
            ctype = STATIC_TYPES.get(os.path.splitext(name)[1])
            # nur Dateien direkt in static/ oder static/vendor/ (Bibliotheken), kein „..“
            if not re.fullmatch(r'(vendor/)?[\w.-]+', name) or '..' in name or not ctype or not os.path.isfile(path):
                return self.send(404, {'error': _('srv.not_found')})
            # Browser darf die Datei behalten, fragt aber jedes Mal nach (ETag) – unverändert kommt nur „304“ zurück
            st = os.stat(path)
            tag = '"%x-%x"' % (int(st.st_mtime), st.st_size)
            if self.headers.get('If-None-Match') == tag:
                self.send_response(304)
                self.send_header('ETag', tag)
                self.end_headers()
                return
            cached = STATIC_CACHE.get(path)
            if not cached or cached[0] != tag:
                with open(path, 'rb') as f:
                    raw = f.read()
                cached = STATIC_CACHE[path] = (tag, raw, gzip.compress(raw, 9))
            self.send(200, cached[1], ctype, {'ETag': tag, 'Cache-Control': 'no-cache'}, packed=cached[2])

        def download(self, uuid):
            fn = entry_info(app.tvh, uuid).get('filename')
            if not file_exists(fn):
                raise ValueError(_('srv.file_not_found'))
            size = os.path.getsize(fn)
            start, end = 0, size - 1
            rng = re.match(r'bytes=(\d*)-(\d*)$', self.headers.get('Range') or '')
            if rng and (rng.group(1) or rng.group(2)):
                if rng.group(1):
                    start = int(rng.group(1))
                    end = min(int(rng.group(2)), end) if rng.group(2) else end
                else:
                    start = max(0, size - int(rng.group(2)))
                if start > end:
                    self.send_response(416)
                    self.send_header('Content-Range', 'bytes */%d' % size)
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
            else:
                self.send_response(200)
            name = os.path.basename(fn)
            ascii_name = name.encode('ascii', 'replace').decode().replace('"', '')
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Disposition', 'attachment; filename="%s"; filename*=UTF-8\'\'%s'
                             % (ascii_name, urllib.parse.quote(name)))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(end - start + 1))
            self.end_headers()
            try:
                with open(fn, 'rb') as f:
                    f.seek(start)
                    left = end - start + 1
                    while left:
                        chunk = f.read(min(left, 1024 * 1024))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Download im Browser abgebrochen

        def playlist(self, uuid):
            """M3U-Datei, mit der VLC die Aufnahme über /api/download streamt."""
            info = entry_info(app.tvh, uuid)
            if not file_exists(info.get('filename')):
                raise ValueError(_('srv.file_not_found'))
            title = ' '.join((info.get('disp_title') or 'Aufnahme').split())
            dur = max(0, (info.get('stop') or 0) - (info.get('start') or 0))
            host = self.headers.get('X-Forwarded-Host') or self.headers.get('Host') or '%s:%d' % self.server.server_address[:2]
            scheme = 'https' if (self.headers.get('X-Forwarded-Proto') or '').lower() == 'https' else 'http'
            # VLC schickt kein Anmelde-Cookie mit – der Link ist deshalb signiert und gilt einige Stunden
            link = app.auth.sign('/api/download?uuid=%s' % urllib.parse.quote(uuid))
            body = ('#EXTM3U\n#EXTINF:%d,%s\n%s://%s%s\n' % (dur, title, scheme, host, link)).encode()
            self.send_m3u(title, body)

        def channel_playlist(self, uuid, profile=None):
            self.send_m3u(*channel_playlist(app.tvh, uuid, self.headers.get('Host'), profile))

        def thumb(self, uuid, size='small'):
            path = thumbnail(entry_info(app.tvh, uuid).get('filename'), size)
            if not path:
                return self.send(404, {'error': _('srv.no_thumb')})
            with open(path, 'rb') as f:
                data = f.read()
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'max-age=604800')
            self.end_headers()
            self.wfile.write(data)

        def icon(self, icon_id):
            data, ctype = channel_icon(app.tvh, icon_id)
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'max-age=86400')
            self.end_headers()
            self.wfile.write(data)

        def send_m3u(self, title, body):
            self.send_file_headers(title + '.m3u', 'audio/x-mpegurl; charset=utf-8', len(body))
            self.wfile.write(body)

        def send_file_headers(self, name, ctype, length=None):
            """Kopfzeilen für einen Download; ohne Länge endet die Antwort mit dem Verbindungsende."""
            name = re.sub(r'[\\/:*?"<>|]', '_', name)
            ascii_name = name.encode('ascii', 'replace').decode()
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Disposition', 'attachment; filename="%s"; filename*=UTF-8\'\'%s'
                             % (ascii_name, urllib.parse.quote(name)))
            if length is None:
                self.close_connection = True
            else:
                self.send_header('Content-Length', str(length))
            self.end_headers()

        def export(self):
            body = json.dumps(export_all(app.tvh, app.recdir), indent=1, ensure_ascii=False).encode()
            self.send_file_headers('tvh-export-%s.json' % time.strftime('%Y-%m-%d'),
                                   'application/json; charset=utf-8', len(body))
            self.wfile.write(body)

        def backup(self, req):
            check_password(app.cfg, req.get('password'))
            conf = app.tvhconf
            info = {'tvh_version': app.tvh.call('serverinfo').get('sw_version'),
                    'created': time.strftime('%Y-%m-%d %H:%M'), 'tvhconf': conf,
                    'recdir': app.cfg.get('recdir') or ''}
            self.send_file_headers('tvheadend-sicherung-%s.tar.gz' % time.strftime('%Y-%m-%d'), 'application/gzip')
            try:
                write_backup(conf, self.wfile, info, with_epg=bool(req.get('epg', True)))
            except (BrokenPipeError, ConnectionResetError):
                pass  # Download im Browser abgebrochen

        def gate(self, path, q=None):
            """Zugriffskontrolle (siehe auth.py): Oberfläche, Texte und Anmelden sind frei, die Daten unter /api
            nur mit Anmeldung (bzw. im Heimnetz). Downloads dürfen auch über einen signierten Link kommen (VLC).
            Gibt True zurück, wenn die Anfrage weiter darf, sonst ist die Antwort schon gesendet."""
            if not path.startswith('/api/') or path in OPEN_PATHS:
                return True
            ok, why = app.auth.allowed(self)
            if ok or (path == '/api/download' and q and
                      app.auth.verify('/api/download?uuid=%s' % q.get('uuid', ''), q.get('exp'), q.get('sig'))):
                return True
            self.send(401, {'error': why, 'login': True})
            return False

        def send_cookie(self, body, cookie):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Set-Cookie', cookie)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            q = dict(urllib.parse.parse_qsl(url.query))
            code = self.lang()
            if not self.gate(url.path, q):
                return
            if url.path == '/':
                url = url._replace(path='/static/index.html')
            if url.path == '/lang.js':  # Texte der Oberfläche, vor allen anderen Skripten geladen
                self.send_response(200)
                self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                data = i18n.script(code)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif url.path.startswith('/static/'):
                self.static(url.path[len('/static/'):])
            elif url.path == '/api/me':
                self.run(lambda: app.auth.info(self, full=False))
            elif url.path == '/api/users':
                self.run(lambda: app.auth.info(self))
            elif url.path == '/api/state':
                self.run(lambda: build_state(app.tvh, app.recdir))
            elif url.path == '/api/config':
                self.run(app.public)
            elif url.path == '/api/download':
                self.run(lambda: self.download(q['uuid']))
            elif url.path == '/api/playlist':
                self.run(lambda: self.playlist(q['uuid']))
            elif url.path == '/api/live':
                self.run(lambda: live_channels(app.tvh))
            elif url.path == '/api/channel-playlist':
                self.run(lambda: self.channel_playlist(q['uuid'], q.get('profile')))
            elif url.path == '/api/qualities':
                self.run(lambda: qualities(app.tvh))
            elif url.path == '/api/thumb':
                self.run(lambda: self.thumb(q['uuid'], q.get('size', 'small')))
            elif url.path == '/api/icon':
                self.run(lambda: self.icon(q['id']))
            elif url.path == '/api/export':
                self.run(self.export)
            elif url.path == '/api/epg':
                self.run(lambda: app.favorites.marked(epg_day(app.tvh, app.posters, app.archive, q.get('start'))))
            elif url.path == '/api/epg-search':
                self.run(lambda: app.favorites.marked(epg_search(app.tvh, q.get('q'), q.get('full') == '1')))
            elif url.path == '/api/favorites':
                self.run(app.favorites.overview)
            elif url.path == '/api/fav-hits':
                self.run(lambda: app.favorites.hits(q.get('id'), q.get('cat')))
            elif url.path == '/api/repeats':
                self.run(lambda: repeats(app.tvh, app.archive, q['id']))
            elif url.path == '/api/epg/event':
                self.run(lambda: event_detail(app.tvh, app.posters, app.archive, q['id']))
            elif url.path == '/api/form':
                self.run(lambda: class_form(app.tvh, q['class']))
            elif url.path == '/api/autorecs':
                self.run(lambda: autorecs(app.tvh))
            elif url.path == '/api/autorec':
                self.run(lambda: autorec_load(app.tvh, q['uuid']))
            elif url.path == '/api/upcoming-entry':
                self.run(lambda: upcoming_load(app.tvh, q.get('uuid')))
            elif url.path == '/api/upcoming':
                self.run(lambda: upcoming(app.tvh))
            elif url.path == '/api/alternatives':
                self.run(lambda: alternatives(app.tvh, app.archive, q['uuid']))
            elif url.path == '/api/jobs':
                self.run(app.jobs.settings)
            elif url.path == '/api/reminders':
                self.run(app.jobs.reminder_list)
            elif url.path == '/api/status':
                self.run(lambda: dict(status(app.tvh, app.recdir), archive=app.archive.stats()))
            elif url.path == '/api/vt':
                self.run(lambda: app.teletext.page(q.get('ch'), int(q.get('p') or 100),
                                                   int(q['s']) if q.get('s') not in (None, '') else None))
            elif url.path == '/api/play-live':
                self.run(lambda: player_stream(self, *live_source(app.tvh, q.get('uuid')), q.get('q', 'pass'),
                                               0, q.get('sid'), busy=lambda: tuners_busy(app.tvh, q.get('uuid'))))
            elif url.path == '/api/live-check':
                self.run(lambda: live_check(app.tvh, q.get('uuid')))
            elif url.path == '/api/play-rec':
                self.run(lambda: player_stream(self, *recording_source(app.tvh, q.get('uuid')), q.get('q', 'pass'),
                                               int(float(q.get('t') or 0)), q.get('sid')))
            elif url.path == '/api/subs':
                self.run(lambda: subtitles(q.get('sid')))
            elif url.path == '/api/scan-status':
                self.run(lambda: scan_status(app.tvh))
            elif url.path == '/api/scan-result':
                self.run(lambda: scan_result(app.tvh))
            elif url.path == '/api/channels':
                self.run(lambda: channel_list(app.tvh))
            elif url.path == '/api/ads':
                self.run(app.ads.summary)
            elif url.path == '/api/ads-cuts':
                self.run(lambda: app.ads.cuts(check_uuid(q.get('uuid'))))
            elif url.path == '/api/reception':
                self.run(lambda: app.reception.history(app.tvh, max(1, min(60, int(q.get('days') or 7)))))
            elif url.path == '/api/tags':
                self.run(lambda: tag_list(app.tvh))
            else:
                self.send(404, {'error': _('srv.not_found')})

        def do_POST(self):
            self.lang()
            length = int(self.headers.get('Content-Length') or 0)
            url = urllib.parse.urlsplit(self.path)
            # Nur von der eigenen Oberfläche: kommt die Anfrage von einer fremden Seite (Origin), ablehnen
            origin = self.headers.get('Origin')
            if origin and urllib.parse.urlsplit(origin).netloc != (self.headers.get('X-Forwarded-Host') or self.headers.get('Host')):
                self.close_connection = True
                return self.send(403, {'error': _('srv.bad_origin')})
            if not self.gate(url.path):
                self.close_connection = True  # Upload nicht gelesen
                return
            if url.path == '/api/upload':  # Rohdaten der Datei, kein JSON
                q = dict(urllib.parse.parse_qsl(url.query))
                self.run(lambda: replace_file(app.tvh, q['uuid'], q.get('name', ''), length, self.rfile))
                return
            if url.path == '/api/restore':  # Rohdaten der Sicherung
                q = dict(urllib.parse.parse_qsl(url.query))
                self.run(lambda: restore(app, length, self.rfile, force=q.get('force') == '1'))
                return
            req = json.loads(self.rfile.read(length) or b'{}')
            if self.path == '/api/login':
                try:
                    cookie = app.auth.login(self, req.get('user'), req.get('password'))
                except ValueError as e:
                    return self.send(401, {'error': str(e)})
                self.send_cookie({'ok': True}, cookie)
            elif self.path == '/api/logout':
                self.send_cookie({'ok': True}, app.auth.logout(self))
            elif self.path == '/api/users':
                self.run(lambda: app.auth.manage(self, req))
            elif self.path == '/api/edit':
                self.run(lambda: do_edit(app.tvh, app.cfg.get('lang') or 'ger', req))
            elif self.path == '/api/remove':
                self.run(lambda: do_remove(app.tvh, req['uuids']))
            elif self.path == '/api/playpos':
                self.run(lambda: set_playpos(app.tvh, check_uuid(req.get('uuid')), int(req.get('pos') or 0),
                                             bool(req.get('done'))))
            elif self.path == '/api/import':
                self.run(lambda: do_import(app.tvh, app.recdir, app.cfg.get('lang') or 'ger', req))
            elif self.path == '/api/delete':
                self.run(lambda: do_delete(app.tvh, req['uuids']))
            elif self.path == '/api/move':
                self.run(lambda: do_move(app.tvh, req['moves']))
            elif self.path == '/api/config':
                self.run(lambda: app.update(req))
            elif self.path == '/api/ui-lang':
                self.run(lambda: app.set_ui_lang(req.get('lang')))
            elif self.path == '/api/trakt':
                self.run(lambda: app.set_trakt(req.get('id'), bool(req.get('clear'))))
            elif self.path == '/api/posters':
                self.run(lambda: poster_status(app.posters, req.get('keys') or [], bool(req.get('urgent'))))
            elif self.path == '/api/scan-start':
                self.run(lambda: scan_start(app.tvh))
            elif self.path == '/api/scan-cancel':
                self.run(lambda: scan_cancel(app.tvh))
            elif self.path == '/api/scan-add':
                self.run(lambda: scan_add(app.tvh, req.get('uuids') or []))
            elif self.path == '/api/scan-delete':
                self.run(lambda: scan_delete(app.tvh, req.get('uuids') or []))
            elif self.path == '/api/fav-cat':
                self.run(lambda: app.favorites.save_cat(req))
            elif self.path == '/api/fav-cat-delete':
                self.run(lambda: app.favorites.delete_cat(req.get('id')))
            elif self.path == '/api/fav-item':
                self.run(lambda: app.favorites.save_item(req))
            elif self.path == '/api/fav-item-delete':
                self.run(lambda: app.favorites.delete_item(req.get('id')))
            elif self.path == '/api/ads-config':
                self.run(lambda: app.ads.configure(req))
            elif self.path == '/api/ads-scan':
                self.run(lambda: app.ads.request(check_uuid(req.get('uuid'))))
            elif self.path == '/api/tag-create':
                self.run(lambda: tag_create(app.tvh, req.get('name')))
            elif self.path == '/api/tag-delete':
                self.run(lambda: tag_delete(app.tvh, req.get('uuid')))
            elif self.path == '/api/tag-toggle':
                self.run(lambda: tag_toggle(app.tvh, req.get('tag'), req.get('channel'), bool(req.get('on'))))
            elif self.path == '/api/channel-numbers':
                self.run(lambda: channel_numbers(app.tvh, req.get('changes')))
            elif self.path == '/api/record-manual':
                self.run(lambda: record_manual(app.tvh, app.cfg.get('lang') or 'ger', req))
            elif self.path == '/api/record':
                self.run(lambda: record_event(app.tvh, req['event'], req.get('config')))
            elif self.path == '/api/autorec-save':
                self.run(lambda: autorec_save(app.tvh, req))
            elif self.path == '/api/autorec-delete':
                self.run(lambda: autorec_delete(app.tvh, req['uuid']))
            elif self.path == '/api/autorec-preview':
                self.run(lambda: autorec_preview(app.tvh, req))
            elif self.path == '/api/move-recording':
                self.run(lambda: move_recording(app.tvh, req['uuid'], req['event']))
            elif self.path == '/api/upcoming-save':
                self.run(lambda: upcoming_save(app.tvh, req))
            elif self.path == '/api/upcoming-cancel':
                self.run(lambda: upcoming_cancel(app.tvh, req['uuid']))
            elif self.path == '/api/upcoming-enable':
                self.run(lambda: upcoming_enable(app.tvh, req['uuid']))
            elif self.path == '/api/jobs':
                self.run(lambda: app.jobs.update(req))
            elif self.path == '/api/remind':
                self.run(lambda: app.jobs.remind(req['event'], bool(req.get('on'))))
            elif self.path == '/api/archive-restore':
                self.run(app.jobs.restore_archive)
            elif self.path == '/api/backup-now':
                self.run(app.jobs.run_backup)
            elif self.path == '/api/notify-test':
                self.run(lambda: {'sent': app.jobs.notify(_('srv.n_test'), _('srv.n_test_text'),
                                                           'tada', 3, url=(req.get('url') or '').strip() or None)})
            elif self.path == '/api/backup':
                self.run(lambda: self.backup(req))
            elif self.path in ('/api/import-preview', '/api/import-apply'):
                self.run(lambda: plan_import(app.tvh, app.recdir, req.get('data'),
                                             req.get('sections') or (), self.path == '/api/import-apply'))
            else:
                self.send(404, {'error': _('srv.not_found')})
    return Handler

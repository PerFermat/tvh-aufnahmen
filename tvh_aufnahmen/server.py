"""HTTP-Server: liefert die Oberfläche aus und bietet die JSON-API an."""
import gzip
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler

from . import cable, hts_import, i18n, metafile, rss, settings_backup
from .ads import remaining
from .autorec import autorec_delete, autorec_load, autorec_preview, autorec_save, autorecs, class_form
from .backup import check_password, restore, write_backup
from .channels import channel_list, channel_numbers, set_icon, tag_create, tag_delete, tag_list, tag_toggle
from .epg import check_uuid, epg_channel, epg_day, epg_marks, epg_search, event_detail, load_event, poster_status, repeats
from .files import file_exists
from .i18n import _
from .live import channel_icon, channel_playlist, live_channels, live_event, qualities
from .marks import download_names, keyframes_around, marks_info, rec_file, step_keyframe, strip, suggest
from .player import live_check, live_source, recording_source, stream as player_stream, subtitles, tuners_busy
from .recordings import delete_unknown, do_delete, do_edit, do_import, do_move, do_remove, replace_file, set_playpos
from .scan import (disable_muxes, revivable_muxes, revive_move, revive_status, revive_try, revive_undo, scan_add,
                   scan_cancel, scan_delete, scan_duplicates, scan_keep, scan_result, scan_start, scan_status, stale_muxes)
from .schedule import (alternatives, move_recording, record_event, record_manual, upcoming, upcoming_bulk_cancel,
                       upcoming_bulk_enable, upcoming_bulk_save, upcoming_cancel, upcoming_enable, upcoming_load,
                       upcoming_save)
from .state import build_state
from .status import status
from .snapshot import snapshot
from .thumbs import thumbnail
from .transfer import export_all, plan_import
from .tvh import entry_info

OPEN_PATHS = {'/api/login', '/api/logout', '/api/me'}  # ohne Anmeldung erreichbar
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
COMPRESSIBLE = re.compile(r'(application/json|text/|application/javascript|application/rss|image/svg)')
STATIC_CACHE = {}  # Pfad → (ETag, Inhalt, gepackt)
STATIC_TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
                '.js': 'text/javascript; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml',
                '.webmanifest': 'application/manifest+json'}


def active_jobs(app):
    """Was die App selbst gerade im Hintergrund tut (für „Läuft gerade“ im Status): Werbeerkennung, Schneiden."""
    out = []
    a = app.ads.active()
    if a:
        out.append(dict(a, kind='previews' if a['stage'] == 'preview' else 'ads', title=entry_info(app.tvh, a['uuid']).get('disp_title') or ''))
    c = app.cutter
    ts = app.timeshift
    if ts.running:
        out.append({'kind': 'timeshift', 'title': ts.running['title'], 'since': ts.running['since'],
                    'pct': ts.progress(), 'left': remaining(time.time() - ts.running['since'], ts.progress())})
    elif c.running:
        pr = c.progress()
        out.append({'kind': 'cut', 'title': next((q.get('title') for q in c.state['queue']
                                                  if q['uuid'] == c.running[0]), ''), 'since': pr['since'],
                    'pct': pr['pct'], 'left': remaining(time.time() - pr['since'], pr['pct']) if pr['since'] else None})
    # was danach drankommt: auf Wunsch eingereihte Werbesuchen und vorgemerkte Schnitte
    running_ad = a['uuid'] if a else None
    out += [{'kind': 'ads', 'wait': True, 'title': entry_info(app.tvh, u).get('disp_title') or ''}
            for u in list(app.ads.wanted) if u != running_ad]
    out += [{'kind': 'cut', 'wait': True, 'title': q.get('title') or ''}
            for q in c.state['queue'] if not (c.running and q['uuid'] == c.running[0])]
    out += [{'kind': 'timeshift', 'wait': True, 'title': j['title']} for j in ts.status()['jobs']
            if not j['ask'] and not (ts.running and ts.running['title'] == j['title'])]
    for uuid, p in list(c.prep.items()):
        if p['state'] == 'running':
            pct = c.prep_status(uuid).get('pct')
            out.append({'kind': 'prep', 'title': entry_info(app.tvh, uuid).get('disp_title') or '',
                        'since': int(p['at']), 'pct': pct, 'left': remaining(time.time() - p['at'], pct)})
    return out


JOB_PROC = {'ads': 'comskip', 'cut': 'ffmpeg', 'prep': 'ffmpeg', 'previews': 'ffmpeg'}  # welcher Kindprozess die Arbeit erledigt


def with_job_cpu(st):
    """Status: an jede laufende Arbeit ihre CPU-Last hängen (% des ganzen Rechners, wie „CPU jetzt“)."""
    names = ((st.get('system') or {}).get('cpu') or {}).get('names') or {}
    for j in st.get('jobs') or []:
        if not j.get('wait') and JOB_PROC.get(j['kind']) in names:
            j['cpu'] = names[JOB_PROC[j['kind']]]
    return st


def hts_upload(length, body):
    """Hochgeladenes Archiv in eine Temp-Datei (Cache) schreiben, die Aufnahmen daraus lesen, Datei löschen."""
    if length <= 0:
        raise ValueError(_('srv.empty_file'))
    folder = os.path.expanduser('~/.cache/tvh-aufnahmen')
    os.makedirs(folder, exist_ok=True)
    if length > shutil.disk_usage(folder).free - 50 * 1024 * 1024:
        raise ValueError(_('srv.no_space_backup'))
    tmp = os.path.join(folder, 'hts-upload.tmp')
    try:
        with open(tmp, 'wb') as f:
            left = length
            while left:
                chunk = body.read(min(left, 1024 * 1024))
                if not chunk:
                    raise ValueError(_('srv.upload_aborted'))
                f.write(chunk)
                left -= len(chunk)
        return hts_import.load(tmp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def make_handler(app):
    def ch_changed(result):
        """Sender oder Senderlisten geändert: Favoriten mit Senderliste neu ermitteln (sofort, nicht erst im Takt)."""
        fav = getattr(app, 'favorites', None)
        if fav:
            fav.channels_changed()
        return result

    # Pfad → Funktion(handler, Anfrage-Parameter). Anmeldung, Sprache und Fehlerbehandlung erledigt der Handler
    # (gate, lang, run); besondere Pfade (Seite, Sprache, Uploads, Anmelden) stehen in do_GET/do_POST.
    GET_ROUTES = {
        '/api/me': lambda h, q: app.auth.info(h, full=False),
        '/api/users': lambda h, q: app.auth.info(h),
        '/api/state': lambda h, q: build_state(app.tvh, app.recdir, app.programme.cached),
        '/api/update': lambda h, q: app.updater.status(),
        '/api/config': lambda h, q: app.public(),
        '/api/timeshift': lambda h, q: app.timeshift.coverage(q['ch'], int(q['start']), int(q['stop'])),
        '/api/timeshift-status': lambda h, q: app.timeshift.status(),
        '/api/timeshift-front': lambda h, q: app.timeshift.offer(q.get('uuid')),
        '/api/download': lambda h, q: h.download(q['uuid'], q.get('name'), q.get('cut') == '1'),
        '/api/download-meta': lambda h, q: metafile.export(app, q['uuid'], q.get('name'), q.get('cut') == '1')[1],
        '/api/download-names': lambda h, q: download_names(app, q['uuid']),
        '/api/marks': lambda h, q: marks_info(app, q['uuid']),
        '/api/marks-all': lambda h, q: app.marks.all(),
        '/api/cut-status': lambda h, q: app.cutter.status(),
        '/api/cut-prepare-status': lambda h, q: app.cutter.prep_status(q.get('uuid')),
        '/api/rec-frame': lambda h, q: h.rec_frame(q['uuid'], float(q.get('t') or 0), q.get('before') == '1',
                                                    q.get('near') == '1'),
        '/api/rec-small': lambda h, q: h.rec_small(q['uuid'], float(q.get('t') or 0)),
        '/api/previews': lambda h, q: h.previews(q['uuid'], int(q.get('from') or 0)),
        '/api/rec-strip': lambda h, q: h.rec_strip(q['uuid'], float(q.get('t') or 0), float(q.get('step') or 0),
                                                    int(q.get('n') or 4)),
        '/api/rec-keyframes': lambda h, q: h.rec_keyframes(q['uuid'], float(q.get('t') or 0), q.get('last')),
        '/api/rec-keyframe': lambda h, q: {'t': step_keyframe(rec_file(app, q['uuid'])['filename'],
                                                              float(q.get('t') or 0), int(q.get('dir') or 1))},
        '/api/playlist': lambda h, q: h.playlist(q['uuid']),
        '/api/live': lambda h, q: live_channels(app.tvh, app.archive),
        '/api/live-event': lambda h, q: live_event(app.tvh, app.archive, app.timeshift, q.get('ch'), q.get('t')),
        '/api/channel-playlist': lambda h, q: h.channel_playlist(q['uuid'], q.get('profile')),
        '/api/qualities': lambda h, q: qualities(app.tvh),
        '/api/thumb': lambda h, q: h.thumb(q['uuid'], q.get('size', 'small')),
        '/api/snapshot': lambda h, q: h.snap('service' if q.get('svc') else 'channel', q.get('svc') or q.get('ch')),
        '/api/icon': lambda h, q: h.icon(q['id']),
        '/api/export': lambda h, q: h.export(),
        '/api/settings-export': lambda h, q: h.send_json_file(settings_backup.file_name(),
                                                              settings_backup.export_settings(app.cfg)),
        '/api/fav-export': lambda h, q: h.send_json_file('favoriten-%s.json' % time.strftime('%Y-%m-%d'),
                                                         app.favorites.export()),
        '/api/epg': lambda h, q: epg_day(app.tvh, app.posters, app.archive, q.get('start')),
        '/api/fav-config': lambda h, q: app.favorites.refresh_info(),
        '/api/epg-marks': lambda h, q: epg_marks(app, q.get('start'), q.get('what')),
        '/api/epg-channel': lambda h, q: app.favorites.marked(epg_channel(app.tvh, app.posters, q.get('uuid'))),
        '/api/epg-search': lambda h, q: app.favorites.marked(epg_search(app.tvh, q.get('q'), q.get('full') == '1')),
        '/api/favorites': lambda h, q: app.favorites.overview(),
        '/api/fav-hits': lambda h, q: app.favorites.hits(q.get('id'), q.get('cat')),
        '/api/epg/season': lambda h, q: app.seasons.status(load_event(app.tvh, app.archive, q['id'], q.get('ch'),
                                                                      q.get('start'))),
        '/api/repeats': lambda h, q: repeats(app.tvh, app.archive, q['id'], q.get('ch'), q.get('start')),
        '/api/epg/event': lambda h, q: app.seasons.detail(event_detail(app.tvh, app.posters, app.archive, q['id'],
                                                                       q.get('ch'), q.get('start'))),
        '/api/form': lambda h, q: class_form(app.tvh, q['class']),
        '/api/autorecs': lambda h, q: autorecs(app.tvh),
        '/api/autorec': lambda h, q: autorec_load(app.tvh, q['uuid']),
        '/api/upcoming-entry': lambda h, q: upcoming_load(app.tvh, q.get('uuid')),
        '/api/upcoming': lambda h, q: upcoming(app.tvh),
        '/api/alternatives': lambda h, q: alternatives(app.tvh, app.archive, q['uuid']),
        '/api/jobs': lambda h, q: app.jobs.settings(),
        '/api/rss-config': lambda h, q: rss.info(app),
        '/api/power-config': lambda h, q: app.power.settings(),
        '/api/dirs': lambda h, q: hts_import.subdirs(q.get('path') or app.recdir or '/'),
        '/api/reminders': lambda h, q: app.jobs.reminder_list(),
        '/api/status': lambda h, q: with_job_cpu(dict(status(app.tvh, app.recdir), archive=app.archive.stats(),
                                                      events=app.events.alive, jobs=active_jobs(app),
                                                      power=app.power.summary() if getattr(app, 'power', None) else None)),
        '/api/vt': lambda h, q: app.teletext.page(q.get('ch'), int(q.get('p') or 100),
            int(q['s']) if q.get('s') not in (None, '') else None),
        '/api/play-live': lambda h, q: player_stream(h, *live_source(app.tvh, q.get('uuid')), q.get('q', 'pass'),
            0, q.get('sid'), busy=lambda: tuners_busy(app.tvh, q.get('uuid'))),
        '/api/live-check': lambda h, q: (q.get('c') and app.shift.leave(q['c'], q.get('uuid')),
                                         live_check(app.tvh, q.get('uuid')))[1],
        '/api/shift': lambda h, q: app.shift.status(q.get('c')),
        '/api/play-shift': lambda h, q: app.shift.play(h, q.get('c'), float(q.get('t') or 0), q.get('q', 'pass')),
        '/api/play-rec': lambda h, q: player_stream(h, *recording_source(app.tvh, q.get('uuid')), q.get('q', 'pass'),
            round(float(q.get('t') or 0), 2), q.get('sid')),
        '/api/subs': lambda h, q: subtitles(q.get('sid')),
        '/api/scan-status': lambda h, q: scan_status(app.tvh),
        '/api/scan-dups': lambda h, q: scan_duplicates(app.tvh),
        '/api/scan-stale': lambda h, q: stale_muxes(app.tvh),
        '/api/scan-revivable': lambda h, q: revivable_muxes(app.tvh),
        '/api/scan-revive-status': lambda h, q: revive_status(app.tvh, q.get('uuid')),
        '/api/cable': lambda h, q: cable.status(app.tvh),
        '/api/scan-result': lambda h, q: scan_result(app.tvh, app.cfg.get('scan_keep') or ()),
        '/api/channels': lambda h, q: channel_list(app.tvh),
        '/api/ads': lambda h, q: app.ads.summary(),
        '/api/reception': lambda h, q: app.reception.history(app.tvh, max(1, min(60, int(q.get('days') or 7)))),
        '/api/tags': lambda h, q: tag_list(app.tvh),
    }

    # Pfad → Funktion(handler, JSON-Daten der Anfrage)
    POST_ROUTES = {
        '/api/import-preview': lambda h, req: plan_import(app.tvh, app.recdir, req.get('data'),
                                                          req.get('sections') or (), False),
        '/api/import-apply': lambda h, req: plan_import(app.tvh, app.recdir, req.get('data'),
                                                        req.get('sections') or (), True),
        '/api/users': lambda h, req: app.auth.manage(h, req),
        '/api/edit': lambda h, req: do_edit(app.tvh, app.cfg.get('lang') or 'ger', req),
        '/api/remove': lambda h, req: do_remove(app.tvh, req['uuids']),
        '/api/playpos': lambda h, req: set_playpos(app.tvh, check_uuid(req.get('uuid')), int(req.get('pos') or 0),
            bool(req.get('done'))),
        '/api/import': lambda h, req: do_import(app.tvh, app.recdir, app.cfg.get('lang') or 'ger', req),
        '/api/delete': lambda h, req: do_delete(app.tvh, req['uuids']),
        '/api/delete-unknown': lambda h, req: delete_unknown(app.tvh, app.recdir, req.get('paths') or []),
        '/api/move': lambda h, req: do_move(app.tvh, req['moves']),
        '/api/config': lambda h, req: app.update(req),
        '/api/ui-lang': lambda h, req: app.set_ui_lang(req.get('lang')),
        '/api/trakt': lambda h, req: app.set_trakt(req.get('id'), bool(req.get('clear'))),
        '/api/posters': lambda h, req: poster_status(app.posters, req.get('keys') or [], bool(req.get('urgent'))),
        '/api/scan-start': lambda h, req: scan_start(app.tvh),
        '/api/scan-cancel': lambda h, req: scan_cancel(app.tvh),
        '/api/scan-add': lambda h, req: scan_add(app.tvh, req.get('uuids') or []),
        '/api/scan-delete': lambda h, req: ch_changed(scan_delete(app.tvh, req.get('uuids') or [])),
        '/api/scan-keep': lambda h, req: scan_keep(app, req.get('uuid'), bool(req.get('keep'))),
        '/api/scan-mux-disable': lambda h, req: disable_muxes(app.tvh, req.get('uuids') or []),
        '/api/scan-revive-try': lambda h, req: revive_try(app.tvh, req.get('uuid')),
        '/api/scan-revive-move': lambda h, req: revive_move(app.tvh, req.get('uuid')),
        '/api/scan-revive-undo': lambda h, req: revive_undo(app.tvh, req.get('uuid')),
        '/api/cable-start': lambda h, req: cable.start(app.tvh, req),
        '/api/cable-cancel': lambda h, req: cable.cancel(app.tvh),
        '/api/cable-clear': lambda h, req: cable.clear(),
        '/api/fav-cat': lambda h, req: app.favorites.save_cat(req),
        '/api/fav-cat-color': lambda h, req: app.favorites.cat_color(req.get('id'), req.get('color')),
        '/api/fav-cat-delete': lambda h, req: app.favorites.delete_cat(req.get('id')),
        '/api/fav-item': lambda h, req: app.favorites.save_item(req),
        '/api/fav-item-delete': lambda h, req: app.favorites.delete_item(req.get('id')),
        '/api/fav-seasons': lambda h, req: app.favorites.season_hint(req),
        '/api/marks-save': lambda h, req: app.marks.save(req.get('uuid'), req, marks_info(app, req.get('uuid'))[
            'duration']),
        '/api/marks-suggest': lambda h, req: suggest(rec_file(app, req.get('uuid'))['filename'], req),
        '/api/marks-delete': lambda h, req: app.marks.delete(req.get('uuid'), user=True),
        '/api/cut-request': lambda h, req: app.cutter.request(req.get('uuid'), req.get('keep')),
        '/api/cut-cancel': lambda h, req: app.cutter.cancel(req.get('uuid')),
        '/api/cut-prepare': lambda h, req: app.cutter.prepare(req.get('uuid')),
        '/api/cut-apply': lambda h, req: app.cutter.apply(req.get('uuid'), req.get('keep')),
        '/api/cut-fix-lengths': lambda h, req: app.cutter.fix_lengths(),
        '/api/fav-bulk': lambda h, req: app.favorites.bulk_update(req.get('ids'), req.get('fields')),
        '/api/fav-bulk-delete': lambda h, req: app.favorites.bulk_delete(req.get('ids')),
        '/api/learn-reset': lambda h, req: app.learn.forget() or app.ads.summary(),
        '/api/ads-config': lambda h, req: app.ads.configure(req),
        '/api/fav-config': lambda h, req: app.favorites.configure(req),
        '/api/update-config': lambda h, req: app.updater.configure(req.get('channel')),
        '/api/update-check': lambda h, req: app.updater.check(),
        '/api/update-install': lambda h, req: app.updater.install(req.get('ref')),
        '/api/ads-scan': lambda h, req: app.ads.request(check_uuid(req.get('uuid'))),
        '/api/tag-create': lambda h, req: ch_changed(tag_create(app.tvh, req.get('name'))),
        '/api/tag-delete': lambda h, req: ch_changed(tag_delete(app.tvh, req.get('uuid'))),
        '/api/tag-toggle': lambda h, req: ch_changed(tag_toggle(app.tvh, req.get('tag'), req.get('channel'),
                                                                    bool(req.get('on')))),
        '/api/channel-numbers': lambda h, req: ch_changed(channel_numbers(app.tvh, req.get('changes'))),
        '/api/record-manual': lambda h, req: record_manual(app.tvh, app.cfg.get('lang') or 'ger', req),
        '/api/record': lambda h, req: app.timeshift.record(
            load_event(app.tvh, app.archive, req['event']) if req.get('front') else None,
            lambda: record_event(app.tvh, req['event'], req.get('config')), req.get('front')),
        '/api/timeshift-join': lambda h, req: app.timeshift.accept(req.get('uuid')),
        '/api/timeshift-discard': lambda h, req: app.timeshift.discard(req.get('uuid')),
        '/api/timeshift-save': lambda h, req: app.timeshift.keep(
            load_event(app.tvh, app.archive, req['event'], req['ch'], req['start'])),
        '/api/shift-start': lambda h, req: app.shift.begin(req.get('c'), req.get('uuid')),
        '/api/shift-stop': lambda h, req: app.shift.leave(req.get('c')),
        '/api/timeshift-config': lambda h, req: app.timeshift.configure(req),
        '/api/autorec-save': lambda h, req: autorec_save(app.tvh, req),
        '/api/autorec-delete': lambda h, req: autorec_delete(app.tvh, req['uuid']),
        '/api/autorec-preview': lambda h, req: autorec_preview(app.tvh, req),
        '/api/move-recording': lambda h, req: move_recording(app.tvh, req['uuid'], req['event']),
        '/api/upcoming-save': lambda h, req: upcoming_save(app.tvh, req),
        '/api/upcoming-cancel': lambda h, req: upcoming_cancel(app.tvh, req['uuid']),
        '/api/upcoming-enable': lambda h, req: upcoming_enable(app.tvh, req['uuid']),
        '/api/rss-config': lambda h, req: rss.configure(app, req),
        '/api/power-config': lambda h, req: app.power.configure(req),
        '/api/hts-read-path': lambda h, req: hts_import.load(os.path.abspath(req.get('path') or '/nicht-angegeben')),
        '/api/rss-key': lambda h, req: dict(rss.info(app), key=rss.key(app, new=True)),
        '/api/upcoming-bulk-cancel': lambda h, req: upcoming_bulk_cancel(app.tvh, req.get('uuids')),
        '/api/upcoming-bulk-enable': lambda h, req: upcoming_bulk_enable(app.tvh, req.get('uuids')),
        '/api/upcoming-bulk-save': lambda h, req: upcoming_bulk_save(app.tvh, req.get('uuids'), req.get('fields')),
        '/api/jobs': lambda h, req: app.jobs.update(req),
        '/api/remind': lambda h, req: app.jobs.remind(req['event'], bool(req.get('on'))),
        '/api/archive-restore': lambda h, req: app.jobs.restore_archive(),
        '/api/settings-restore': lambda h, req: app.jobs.restore_settings(req),
        '/api/fav-import': lambda h, req: app.favorites.import_data(req.get('data'), req.get('mode')),
        '/api/backup-now': lambda h, req: app.jobs.run_backup(),
        '/api/notify-test': lambda h, req: {'sent': app.jobs.notify(_('srv.n_test'), _('srv.n_test_text'),
            'tada', 3, url=(req.get('url') or '').strip() or None)},
        '/api/backup': lambda h, req: h.backup(req),
    }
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

        def download(self, uuid, name=None, cut=False):
            fn = entry_info(app.tvh, uuid).get('filename')
            if not file_exists(fn):
                raise ValueError(_('srv.file_not_found'))
            name = metafile.video_name(name, fn, cut)
            if cut:  # geschnittene Fassung: vorher vorbereitet (cutter.prepare), immer MPEG-TS
                fn = app.cutter.prepared(uuid)
                if not fn:
                    raise ValueError(_('srv.cut_not_prepared'))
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
            host = (self.headers.get('X-Forwarded-Host') or self.headers.get('Host')
                    or '%s:%d' % self.server.server_address[:2])
            scheme = 'https' if (self.headers.get('X-Forwarded-Proto') or '').lower() == 'https' else 'http'
            # VLC schickt kein Anmelde-Cookie mit – der Link ist deshalb signiert und gilt einige Stunden
            link = app.auth.sign('/api/download?uuid=%s' % urllib.parse.quote(uuid))
            body = ('#EXTM3U\n#EXTINF:%d,%s\n%s://%s%s\n' % (dur, title, scheme, host, link)).encode()
            self.send_m3u(title, body)

        def channel_playlist(self, uuid, profile=None):
            self.send_m3u(*channel_playlist(app.tvh, uuid, self.headers.get('Host'), profile))

        def thumb(self, uuid, size='small'):
            self.send_jpeg(thumbnail(entry_info(app.tvh, uuid).get('filename'), size), 604800)

        def rec_frame(self, uuid, t, before=False, near=False):
            """Standbild für den Schnittmarken-Dialog – meist schon vorausberechnet (frames.py); für dieselbe Datei
            und Zeit ändert es sich nicht, der Browser darf es behalten. near: Vorschau auf der Zeitleiste des Players."""
            fn = entry_info(app.tvh, uuid).get('filename')
            if not file_exists(fn):
                raise ValueError(_('srv.file_not_found'))
            data = app.frames.preview(fn, t) if near else app.frames.get(fn, t, before)
            if not data:
                return self.send(404, {'error': _('srv.no_thumb')})
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'private, max-age=3600')
            self.end_headers()
            self.wfile.write(data)

        def rec_small(self, uuid, t):
            """Ein kleines Bild des Bilderbogens (I-Bild bei t)."""
            data = app.frames.small(rec_file(app, uuid)['filename'], t)
            if not data:
                return self.send(404, {'error': _('srv.no_thumb')})
            self.send(200, data, 'image/jpeg', {'Cache-Control': 'private, max-age=3600'})

        def previews(self, uuid, start):
            """Vorschaubilder der Zeitleiste ab Byte start; der Kopf X-State sagt, ob noch welche kommen (previews.py)."""
            state, data = app.previews.read(uuid, rec_file(app, uuid)['filename'], max(0, start))
            self.send(200, data, 'application/octet-stream', {'X-State': state, 'Cache-Control': 'no-store'})

        def rec_strip(self, uuid, t, step, n):
            """Stellen des Bilderbogens; die Bilder dazu holt der Browser einzeln (rec-small)."""
            app.frames.drop()
            return strip(rec_file(app, uuid)['filename'], t, max(0.0, step), n)

        def rec_keyframes(self, uuid, t, last):
            """I-Bilder um die Position; danach die Bilder für die Knöpfe vorausberechnen (neu priorisiert)."""
            fn = rec_file(app, uuid)['filename']
            res = keyframes_around(fn, t)
            app.frames.plan(fn, res.get('cut', t), last)
            return res

        def snap(self, kind, uuid):
            self.send_jpeg(snapshot(app.tvh, kind, uuid), 0)

        def send_jpeg(self, path, max_age):
            if not path:
                return self.send(404, {'error': _('srv.no_thumb')})
            with open(path, 'rb') as f:
                data = f.read()
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'max-age=%d' % max_age if max_age else 'no-store')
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
            self.send_json_file('tvh-export-%s.json' % time.strftime('%Y-%m-%d'), export_all(app.tvh, app.recdir))

        def send_json_file(self, name, obj):
            body = json.dumps(obj, indent=1, ensure_ascii=False).encode()
            self.send_file_headers(name, 'application/json; charset=utf-8', len(body))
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

        def feed(self, path, q):
            """RSS-Feed (rss.py): mit dem Schlüssel aus dem Link oder wie die Oberfläche angemeldet."""
            if not rss.key_ok(app, q.get('key')) and not app.auth.allowed(self)[0]:
                return self.send(401, {'error': _('srv.login_required')})
            link = ((app.cfg.get('notify') or {}).get('link') or '').strip().rstrip('/')
            if not link:
                proto = self.headers.get('X-Forwarded-Proto') or 'http'
                link = '%s://%s' % (proto, self.headers.get('X-Forwarded-Host') or self.headers.get('Host') or '')
            try:
                body = (rss.favorites_feed(app, link, q.get('cat')) if path.endswith('favoriten.xml')
                        else rss.channels_feed(app, link, tag=q.get('liste') or q.get('cat')))
            except ValueError as e:  # unbekannte Senderliste oder Kategorie im Link
                return self.send(404, {'error': str(e)})
            except OSError as e:
                return self.send(502, {'error': str(e)})
            self.send(200, body, 'application/rss+xml; charset=utf-8', headers={'Cache-Control': 'no-store'})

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
            elif url.path in ('/rss/favoriten.xml', '/rss/sender.xml'):
                self.feed(url.path, q)
            else:
                route = GET_ROUTES.get(url.path)
                if route:
                    self.run(lambda: route(self, q))
                else:
                    self.send(404, {'error': _('srv.not_found')})

        def do_POST(self):
            self.lang()
            length = int(self.headers.get('Content-Length') or 0)
            url = urllib.parse.urlsplit(self.path)
            # Nur von der eigenen Oberfläche: kommt die Anfrage von einer fremden Seite (Origin), ablehnen
            origin = self.headers.get('Origin')
            own = self.headers.get('X-Forwarded-Host') or self.headers.get('Host')
            if origin and urllib.parse.urlsplit(origin).netloc != own:
                self.close_connection = True
                return self.send(403, {'error': _('srv.bad_origin')})
            if not self.gate(url.path):
                self.close_connection = True  # Upload nicht gelesen
                return
            if url.path == '/api/upload':  # Rohdaten der Datei, kein JSON
                q = dict(urllib.parse.parse_qsl(url.query))
                self.run(lambda: replace_file(app.tvh, q['uuid'], q.get('name', ''), length, self.rfile))
                return
            if url.path == '/api/channel-icon':  # Rohdaten des Bildes
                q = dict(urllib.parse.parse_qsl(url.query))
                self.run(lambda: set_icon(app.tvh, q.get('uuid'), length, self.rfile))
                return
            if url.path == '/api/hts-read':  # hochgeladene .hts-Sicherung (Archiv), nur Aufnahmen übernehmen
                self.run(lambda: hts_upload(length, self.rfile))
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
            else:
                route = POST_ROUTES.get(url.path)
                if route:
                    self.run(lambda: route(self, req))
                else:
                    self.send(404, {'error': _('srv.not_found')})
    return Handler

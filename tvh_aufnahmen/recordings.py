"""Änderungen an Aufnahmen: importieren, bearbeiten, Datei ersetzen, löschen, bereinigen."""
import json
import os
import re
import shutil
import time
import urllib.error

from .files import VIDEO_EXT, file_exists
from .i18n import _
from .tvh import entry_info, file_moved

UNKNOWN_CHANNEL = 'Unbekannt'


def create_entry(tvh, conf):
    """Legt einen Aufnahme-Eintrag an und gibt die neue uuid zurück (None, wenn TVHeadend ablehnt).
    Ohne Sender legt TVHeadend stillschweigend nichts an (Antwort 200 mit leerem {})."""
    if not conf.get('channel') and not conf.get('channelname'):
        conf = dict(conf, channelname=UNKNOWN_CHANNEL)
    return tvh.call('dvr/entry/create', conf=json.dumps(conf)).get('uuid')


# „Season 2.Episode 5/10“, übersetzt („Staffel 2.Folge 5“) oder kurz wie im EPG („s02.e05“); auch nur eines davon
EPISODE_RE = re.compile(r'([^\d.]+?)\s*(\d+(?:/\d+)?)(?:\.[^\d.]+?(\d+(?:/\d+)?))?$')


def episode_text(s):
    """Staffel/Folge in der Schreibweise, die TVHeadend versteht („Season 2.Episode 5“) – die Anzeige ist übersetzt
    und käme sonst nur als freier Text an. Anderes bleibt, wie es ist."""
    s = (s or '').strip()
    m = EPISODE_RE.match(s)
    if not m:
        return s
    word, first, second = m.groups()
    first, second = (re.sub(r'\b0+(?=\d)', '', x or '') for x in (first, second))
    if second:
        return 'Season %s.Episode %s' % (first, second)
    if word[0].lower() in 'st':  # Season, Staffel, Saison, Temporada … – ohne Folge kennt TVHeadend nur Text
        return s
    return 'Episode ' + first


def episode_of(tvh, uuid, info):
    """Staffel/Folge eines Eintrags für create_entry. Dort heißt das Feld „episode“; das angezeigte „episode_disp“
    nimmt TVHeadend beim Anlegen nicht an. Genau steht es nur in der Rohfassung (braucht Admin-Rechte)."""
    if not info.get('episode_disp'):
        return None
    try:
        raw = tvh.call('raw/export', uuid=uuid)
        if raw and isinstance(raw, list) and raw[0].get('episode'):
            return raw[0]['episode']
    except (urllib.error.HTTPError, ValueError):
        pass
    return episode_text(info['episode_disp'])


# Nur für dieselbe Aufnahme in derselben Installation (nicht im Export)
SAME_FIELDS = ('dvb_eid', 'directory', 'noresched', 'norerecord', 'errors', 'data_errors', 'create', 'watched')


def file_details(tvh, uuid, times=True):
    """Bild- und Tonspuren der Datei und (times) ihre genauen Aufnahmezeiten, wie TVHeadend sie sich gemerkt hat –
    nur aus der Rohfassung (braucht Admin-Rechte), sonst {}."""
    try:
        raw = tvh.call('raw/export', uuid=uuid)
        f = raw[0]['files'][-1]
        return {k: f[k] for k in ('info',) + (('start', 'stop') if times else ()) if f.get(k)}
    except (urllib.error.HTTPError, ValueError, LookupError, TypeError, AttributeError):
        return {}


def copy_conf(tvh, uuid, info):
    """Alle Angaben eines Eintrags, um ihn mit create_copy neu anzulegen."""
    conf = {k: info[k] for k in COPY_FIELDS + SAME_FIELDS + ('title', 'subtitle', 'description', 'autorec')
            if info.get(k) not in (None, '', [], {})}
    episode = episode_of(tvh, uuid, info)
    if episode:
        conf['episode'] = episode
    return conf


def create_linked(tvh, conf):
    """Wie create_entry; lehnt TVHeadend den Eintrag als Dublette seiner Serienaufnahme ab, dann ohne diese."""
    new = create_entry(tvh, conf)
    if not new and conf.get('autorec'):
        new = create_entry(tvh, {k: v for k, v in conf.items() if k != 'autorec'})
    return new


def keep_creator(tvh, conf, new):
    """Beim Anlegen trägt TVHeadend den angemeldeten Benutzer als Ersteller ein – danach den ursprünglichen setzen."""
    if new and conf.get('creator'):
        try:
            tvh.call('idnode/save', node=json.dumps({'uuid': new, 'creator': conf['creator']}))
        except (OSError, ValueError):
            pass  # nur eine Angabe am Rande
    return new


def create_copy(tvh, conf, old):
    """Neuer Eintrag anstelle von old, der danach gelöscht wird. Gehört er zu einer Serienaufnahme mit
    Dublettenprüfung, hielte TVHeadend ihn für eine Dublette von old – der bekommt deshalb vorher einen anderen
    Titel (den alten zurück, falls es nicht klappt)."""
    if not conf.get('autorec'):
        return keep_creator(tvh, conf, create_entry(tvh, conf))
    title = entry_info(tvh, old).get('disp_title') or ''
    rename = lambda t: tvh.call('idnode/save', node=json.dumps({'uuid': old, 'disp_title': t}))  # noqa: E731
    new = None
    try:
        rename('.tvha-alt-' + old)
        new = create_linked(tvh, conf)
        return keep_creator(tvh, conf, new)
    finally:
        if not new:
            rename(title)


NO_EXTRA = -2  # Vor-/Nachlauf „keiner“ (0 hieße „Standard aus den Einstellungen“, siehe cutter.set_length)
IMPORT_EXTRA = ('start_extra', 'stop_extra', 'playcount', 'playposition')
# Weitere Angaben aus einer Metadaten-Datei (metafile.py), soweit sie in jeder Installation gelten
EXTRA_FIELDS = ('summary', 'genre', 'image', 'fanart_image', 'copyright_year', 'age_rating', 'category', 'keyword',
                'credits', 'first_aired', 'content_type', 'uri')


def do_import(tvh, recdir, lang, req):
    path = req['path']
    real = os.path.realpath(path)
    if not real.startswith(os.path.realpath(recdir) + os.sep) or not os.path.isfile(real):
        raise ValueError(_('srv.file_outside'))
    start, stop = int(req['start']), int(req['stop'])
    if stop <= start:
        raise ValueError(_('srv.end_after_start'))
    if stop >= time.time():
        raise ValueError(_('srv.import_end_past'))
    title = (req.get('title') or '').strip()
    if not title:
        raise ValueError(_('srv.need_title'))
    conf = {'enabled': True, 'start': start, 'stop': stop, 'title': {lang: title},
            'comment': (req.get('comment') or _('srv.imported')).strip(),
            'files': [{'filename': path}]}
    for key in ('subtitle', 'description'):
        val = (req.get(key) or '').strip()
        if val:
            conf[key] = {lang: val}
    if req.get('channel'):
        conf['channel'] = req['channel']
    conf['channelname'] = (req.get('channelname') or '').strip()
    for key in IMPORT_EXTRA:  # aus einer Sicherung (hts_import): Vor-/Nachlauf und Angesehen-Stand
        if isinstance(req.get(key), int) and (req[key] >= 0 or req[key] == NO_EXTRA and key.endswith('_extra')):
            conf[key] = req[key]
    if isinstance(req.get('episode'), (dict, str)) and req['episode']:  # Staffel/Folge, ebenfalls aus der Sicherung
        conf['episode'] = req['episode']
    if isinstance(req.get('extra'), dict):
        conf.update({k: v for k, v in req['extra'].items() if k in EXTRA_FIELDS and v not in (None, '', [], {})})
    uuid = create_entry(tvh, conf)
    if not uuid:
        raise ValueError(_('srv.entry_not_created', f=os.path.basename(path)))
    return {'uuid': uuid}


def do_delete(tvh, uuids):
    entries = {e['uuid']: e for e in tvh.entries()}
    now = time.time()
    safe = []
    for u in uuids:
        e = entries.get(u)
        # Nur löschen, wenn die Datei wirklich fehlt – sonst würde TVHeadend sie mitlöschen.
        if e and e.get('stop', 0) < now and not file_exists(e.get('filename')):
            safe.append(u)
    if safe:
        tvh.call('idnode/delete', uuid=json.dumps(safe))
    return {'deleted': len(safe), 'skipped': len(uuids) - len(safe)}


UNKNOWN_QUIET = 600  # Sekunden: so lange unverändert muss eine Datei sein, bevor sie gelöscht werden darf


def delete_unknown(tvh, recdir, paths):
    """Nicht eingetragene Dateien endgültig löschen (z. B. Reste eines abgebrochenen Schnitts). Nur Dateien im
    Aufnahmeordner, die zu keinem Eintrag gehören, keine versteckten (Schnitt-Vorbereitung) und keine, die gerade
    noch geschrieben werden (in den letzten UNKNOWN_QUIET Sekunden geändert)."""
    known = {os.path.realpath(e['filename']) for e in tvh.entries() if e.get('filename')}
    root = os.path.realpath(recdir) + os.sep if recdir else None
    deleted, skipped = 0, []
    for p in paths:
        rp = os.path.realpath(p or '')
        ok = (root and rp.startswith(root) and os.path.isfile(rp) and rp not in known
              and not any(part.startswith('.') for part in rp[len(root):].split(os.sep))
              and time.time() - os.path.getmtime(rp) > UNKNOWN_QUIET)
        if not ok:
            skipped.append(os.path.basename(p or ''))
            continue
        os.remove(rp)
        deleted += 1
    return {'deleted': deleted, 'skipped': skipped}


def do_move(tvh, moves):
    done = 0
    for m in moves:
        if file_exists(m['src']) or not file_exists(m['dst']):
            continue
        file_moved(tvh, m['src'], m['dst'])
        done += 1
    return {'moved': done, 'skipped': len(moves) - done}


# Felder, die beim Neuanlegen eines Eintrags (Beschreibung ändern) übernommen werden
COPY_FIELDS = ('channel', 'channelname', 'start', 'stop', 'start_extra', 'stop_extra', 'comment',
               'config_name', 'owner', 'creator', 'pri', 'retention', 'removal', 'summary',
               'genre', 'image', 'fanart_image', 'copyright_year', 'age_rating', 'category',
               'keyword', 'credits', 'first_aired', 'content_type', 'playcount', 'playposition', 'uri')


def do_edit(tvh, lang, req):
    norm = lambda s: (s or '').replace('\r\n', '\n').strip()  # Browser senden \r\n
    title = norm(req.get('title'))
    subtitle = norm(req.get('subtitle'))
    if not title:
        raise ValueError(_('srv.need_title'))
    info = entry_info(tvh, req['uuid'])
    desc = req.get('description')
    if desc is None or norm(desc) == norm(info.get('disp_description')):
        tvh.call('idnode/save', node=json.dumps({'uuid': req['uuid'], 'disp_title': title,
                                                 'disp_subtitle': subtitle}))
        return {'uuid': req['uuid']}
    return recreate_entry(tvh, req['uuid'], info, lang, title, subtitle, norm(desc))


def recreate_entry(tvh, uuid, info, lang, title, subtitle, desc):
    """Die Beschreibung fertiger Aufnahmen ist in TVHeadend 4.3 schreibgeschützt.
    Deshalb wird der Eintrag mit neuer Beschreibung neu angelegt. Den alten Eintrag
    zu löschen würde die Videodatei mitlöschen – daher zeigt er vorher auf einen
    leeren Platzhalter, und nur der wird mitgelöscht."""
    fn = info.get('filename')
    if not file_exists(fn):
        raise ValueError(_('srv.edit_no_file'))
    conf = copy_conf(tvh, uuid, info)
    for k in ('subtitle', 'description'):
        conf.pop(k, None)
    conf.update(enabled=True, title={lang: title}, files=[dict(file_details(tvh, uuid), filename=fn)])
    if subtitle:
        conf['subtitle'] = {lang: subtitle}
    if desc:
        conf['description'] = {lang: desc}
    placeholder = fn + '.alter-eintrag'
    open(placeholder, 'wb').close()
    new = None
    try:
        file_moved(tvh, fn, placeholder)
        if entry_info(tvh, uuid).get('filename') != placeholder:
            raise ValueError(_('srv.edit_old_failed'))
        new = create_copy(tvh, conf, uuid)
        if not new:
            raise ValueError(_('srv.edit_new_failed'))
        tvh.call('idnode/delete', uuid=json.dumps([uuid]))
    except Exception:
        if not new:
            file_moved(tvh, placeholder, fn)  # alten Eintrag zurück auf die Videodatei
        raise
    finally:
        if os.path.exists(placeholder):
            os.remove(placeholder)
    return {'uuid': new}


def set_playpos(tvh, uuid, pos, done=False):
    """Wiedergabestand in TVHeadend speichern (dieselben Felder nutzt Kodi): Position in Sekunden, beim
    Ende playcount + 1 und Position 0; done=False mit pos=0 setzt „angesehen“ zurück."""
    info = entry_info(tvh, uuid)
    played = info.get('playcount') or 0
    if done:
        played, pos = max(1, played + (0 if played else 1)), 0
    elif done is False and pos == 0:
        played = 0
    node = {'uuid': uuid, 'playposition': max(0, int(pos)), 'playcount': played}
    tvh.call('idnode/save', node=json.dumps(node))
    return {'pos': node['playposition'], 'played': played}


def do_remove(tvh, uuids):
    """Löscht Aufnahmen samt Datei über TVHeadend."""
    if uuids:
        tvh.call('dvr/entry/remove', uuid=json.dumps(uuids))
    return {'removed': len(uuids)}


def replace_file(tvh, uuid, name, length, body):
    """Ersetzt die Datei einer Aufnahme durch den hochgeladenen Inhalt."""
    old = entry_info(tvh, uuid).get('filename')
    if not file_exists(old):
        raise ValueError(_('srv.replace_no_old'))
    ext = os.path.splitext(name)[1].lower()
    if ext not in VIDEO_EXT:
        raise ValueError(_('srv.not_video', f=name))
    if length <= 0:
        raise ValueError(_('srv.empty_file'))
    if length > shutil.disk_usage(os.path.dirname(old)).free - 100 * 1024 * 1024:
        raise ValueError(_('srv.no_space_file'))
    new = os.path.splitext(old)[0] + ext
    if new != old and os.path.exists(new):
        raise ValueError(_('srv.file_exists', f=new))
    tmp = new + '.upload'  # keine Video-Endung: taucht nicht als „nicht eingetragen“ auf
    try:
        with open(tmp, 'wb') as f:
            left = length
            while left:
                chunk = body.read(min(left, 1024 * 1024))
                if not chunk:
                    raise ValueError(_('srv.upload_aborted'))
                f.write(chunk)
                left -= len(chunk)
        os.replace(tmp, new)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if new != old:
        file_moved(tvh, old, new)
        if entry_info(tvh, uuid).get('filename') != new:
            raise ValueError(_('srv.replace_path_failed'))
        os.remove(old)
    return {'filename': new, 'size': length}

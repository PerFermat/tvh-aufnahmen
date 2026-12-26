"""Metadaten-Datei zu einer heruntergeladenen Aufnahme (<Dateiname>.json): Titel, Untertitel, Beschreibung, Sender,
Zeiten, Staffel/Folge … – damit sich der Film in eine andere TVHeadend-Installation übernehmen lässt.

Dort gelesen unter „Nicht eingetragene Dateien“: von selbst, wenn sie neben der Videodatei liegt (sidecar), sonst im
Browser ausgewählt (unknown.js htsMeta). Aufbau wie die Einträge von hts_import.slim, dazu „extra“ mit den übrigen
Feldern (recordings.EXTRA_FIELDS)."""
import json
import os

from .marks import rec_file, safe_name
from .recordings import EXTRA_FIELDS, NO_EXTRA, episode_of

FORMAT = 'tvh-aufnahmen-metadaten'
MAX_SIZE = 1 << 20
NUMBERS = ('size', 'start', 'stop', 'start_extra', 'stop_extra', 'playcount', 'playposition')
TEXTS = ('name', 'title', 'subtitle', 'description', 'channelname')


def video_name(name, fn, cut):
    """Name, unter dem der Browser die Datei speichert; die geschnittene Fassung ist immer MPEG-TS."""
    ext = os.path.splitext(fn)[1]
    name = safe_name(name or '')
    name = (name if name.lower().endswith(ext.lower()) else name + ext) if name else os.path.basename(fn)
    return os.path.splitext(name)[0] + '.ts' if cut else name


def export(app, uuid, name=None, cut=False):
    """(Dateiname, Inhalt) der Metadaten-Datei – cut: passend zur geschnittenen Fassung (Länge, kein Vor-/Nachlauf)."""
    e = rec_file(app, uuid)
    fn, start, stop = e['filename'], int(e.get('start') or 0), int(e.get('stop') or 0)
    # 0 hieße in der anderen Installation „Standard aus den Einstellungen“ – deshalb die wirklichen Minuten
    before = int(e.get('start_extra') or 0) or round((start - int(e.get('start_real') or start)) / 60)
    after = int(e.get('stop_extra') or 0) or round((int(e.get('stop_real') or stop) - stop) / 60)
    video, pos, size = video_name(name, fn, cut), int(e.get('playposition') or 0), os.path.getsize(fn)
    if cut:
        ready = app.cutter.prepared(uuid)
        want = app.cutter.prep[uuid]['plan']['want'] if ready else app.cutter.plan(uuid, auto=True)['want']
        size = os.path.getsize(ready) if ready else 0
        stop, before, after, pos = start + int(round(want)), 0, 0, 0
    extra = {k: e[k] for k in EXTRA_FIELDS if e.get(k) not in (None, '', 0, [], {})}
    for k in ('image', 'fanart_image'):  # nur Adressen, die auch anderswo gelten (nicht imagecache/…)
        if not str(extra.get(k) or 'http').startswith('http'):
            del extra[k]
    return os.path.splitext(video)[0] + '.json', {
        'format': FORMAT, 'version': 1, 'name': video, 'size': size, 'title': e.get('disp_title') or '',
        'subtitle': e.get('disp_subtitle') or '', 'description': e.get('disp_description') or '',
        'channelname': e.get('channelname') or '', 'start': start, 'stop': stop,
        'start_extra': before if before > 0 else NO_EXTRA, 'stop_extra': after if after > 0 else NO_EXTRA,
        'playcount': int(e.get('playcount') or 0), 'playposition': pos,
        'episode': episode_of(app.tvh, uuid, e), 'extra': extra}


def parse(d):
    """Inhalt einer Metadaten-Datei geprüft zurückgeben – None, wenn es keine ist."""
    if not isinstance(d, dict) or d.get('format') != FORMAT or not isinstance(d.get('title'), str) or not d['title']:
        return None
    out = {k: d[k] if isinstance(d.get(k), str) else '' for k in TEXTS}
    out.update({k: d[k] if type(d.get(k)) is int else 0 for k in NUMBERS})
    if out['stop'] <= out['start']:
        return None
    out['episode'] = d['episode'] if isinstance(d.get('episode'), (dict, str)) and d['episode'] else None
    out['extra'] = d['extra'] if isinstance(d.get('extra'), dict) else {}
    return out


def sidecar(path):
    """Metadaten-Datei neben der Videodatei (gleicher Name, .json) oder None."""
    p = os.path.splitext(path)[0] + '.json'
    try:
        if os.path.getsize(p) > MAX_SIZE:
            return None
        with open(p, encoding='utf-8') as f:
            return parse(json.load(f))
    except (OSError, ValueError):
        return None

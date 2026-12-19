"""Programmzeitschrift: ein Tag, Suche über alle Tage, Detailfenster einer Sendung, Wiederholungen – dazu
Gemeinsames für schedule.py, autorec.py und favorites.py (geplant?, Filter wie bei Serienaufnahmen, Kürzen)."""
import json
import re
import threading
import time
from datetime import datetime

from .epg_archive import norm_title as _norm
from .i18n import _
from .posters import attach
from .tvh import icon_url


EVENT_FIELDS = ('eventId', 'channelUuid', 'title', 'subtitle', 'description', 'start', 'stop',
                'hd', 'subtitled', 'widescreen', 'audiodesc')


GRID_TEXT = 1500  # Zeichen Beschreibung in der Übersicht (reicht für ~40 Zeilen); vollständig im Detailfenster


def day_start(ts):
    """Mitternacht (Ortszeit) des Tages, in dem ts liegt."""
    return int(datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def day_end(start):
    """Nächste Mitternacht; über das Datum gerechnet, damit Sommer-/Winterzeit stimmt."""
    return day_start(start + 26 * 3600)


def upcoming_entries(tvh):
    return tvh.call('dvr/entry/grid_upcoming', limit=100000).get('entries', [])


def planned_entries(tvh):
    """Geplante Termine ohne übersprungene (abgeschaltete) – für die Markierung „geplant“."""
    return [e for e in upcoming_entries(tvh) if e.get('enabled', True) is not False]


def shorten(text, n):
    """Text auf höchstens n Zeichen kürzen, am Wortende, mit „…“."""
    return text if len(text or '') <= n else text[:n].rsplit(' ', 1)[0] + ' …'


def planned_check(tvh):
    """Prüffunktion: Ist eine Sendung (EPG-Eintrag) zur Aufnahme geplant? Über die Sendungskennung oder Sender
    und Startzeit – nach einem Neustart vergibt TVHeadend neue Kennungen. Übersprungene Termine zählen nicht."""
    planned = planned_entries(tvh)
    by_event = {e.get('broadcast') for e in planned if e.get('broadcast')}
    by_time = {(e.get('channel'), e.get('start')) for e in planned}
    return lambda e: e.get('eventId') in by_event or (e.get('channelUuid'), e.get('start')) in by_time


def _dvr_for(entries, ev):
    """Der Termin zu einer Sendung – über die Sendungskennung oder Sender und Startzeit."""
    return next((e for e in entries if e.get('broadcast') == ev.get('eventId')
                 or (e.get('channel'), e.get('start')) == (ev.get('channelUuid'), ev.get('start'))), None)


def grid(tvh, path, **params):
    """Einträge einer Liste von TVHeadend. Fehlt „entries“ (leere oder abgebrochene Antwort), ist das ein Fehler
    und kein leeres Programm – sonst sähe ein Tag leer aus bzw. bestünde nur aus dem Archiv."""
    res = tvh.call(path, **params)
    if not isinstance(res, dict) or not isinstance(res.get('entries'), list):
        raise OSError(_('srv.tvh_incomplete'))
    return res['entries']


NIGHT_HOURS = 4  # so viele Stunden des Folgetags zeigt ein Tag im Programm noch mit


def epg_day(tvh, posters, archive, start=None):
    start = day_start(int(start) if start else time.time())
    end = day_end(start)
    # Die Nacht bis 4 Uhr gehört noch zum Abend: hinten angehängt (am Folgetag steht sie zusätzlich oben)
    ext = int(datetime.fromtimestamp(end).replace(hour=NIGHT_HOURS).timestamp())
    # Zwei Bedingungen auf dasselbe Feld wertet TVHeadend nicht zuverlässig aus.
    flt = [{'field': 'stop', 'type': 'numeric', 'value': start, 'comparison': 'gt'},
           {'field': 'start', 'type': 'numeric', 'value': ext, 'comparison': 'lt'}]
    raw = grid(tvh, 'epg/events/grid', filter=json.dumps(flt), limit=100000)
    # Was bald läuft, gleich archivieren – TVHeadend löscht Sendungen, sobald sie vorbei sind
    archive.store([e for e in raw if e.get('start', 0) < time.time() + 3 * 3600])
    events = [{k: e.get(k) for k in EVENT_FIELDS} for e in raw if start <= e.get('start', 0) < ext]
    # Über Sender und Startzeit abgleichen – nach einem Neustart vergibt TVHeadend neue Kennungen
    known = {(e['channelUuid'], e['start']) for e in events}
    seen = set()
    for e in sorted(archive.day(start, ext), key=lambda e: -int(e['eventId'])):  # neueste Angaben zuerst
        key = (e.get('channelUuid'), e['start'])
        if key not in known and key not in seen:
            seen.add(key)
            events.append(dict({k: e.get(k) for k in EVENT_FIELDS}, archived=True))
    # Läuft vom Vortag herein: im Block 0–4 als Fortsetzung (aus TVHeadend, für vergangene Tage aus dem Archiv)
    carry = [{k: e.get(k) for k in EVENT_FIELDS} for e in raw if e.get('start', 0) < start < e.get('stop', 0)]
    if not carry:
        carry = [dict({k: e.get(k) for k in EVENT_FIELDS}, archived=True) for e in archive.day(start - 86400, start)
                 if e.get('stop', 0) > start]
    for e in events:
        e['description'] = shorten(e.get('description'), GRID_TEXT)
    with_epg = {e['channelUuid'] for e in events}
    tags = {t['uuid']: t['name'] for t in tvh.call('channeltag/grid', limit=1000).get('entries', [])}
    channels = []
    for c in grid(tvh, 'channel/grid', limit=100000):
        channels.append({'uuid': c['uuid'], 'name': c.get('name') or '', 'number': c.get('number') or 0,
                         'icon': icon_url(c),
                         'tags': [tags[t] for t in c.get('tags', []) if t in tags], 'tagids': c.get('tags', []),
                         'epg': c['uuid'] in with_epg})
    channels.sort(key=lambda c: (c['number'] or 1 << 30, c['name'].lower()))
    events.sort(key=lambda e: e['start'])
    remember_day(start, events, carry)
    return {'start': start, 'end': end, 'prev': day_start(start - 1), 'next': end,
            'channels': channels, 'events': events, 'carry': carry, 'posters_pending': attach(posters, events)}


# Die Kennzeichen (geplant, Staffel/Folge, Favoriten) kommen getrennt nach der Zeitschrift (epg_marks) – der
# Favoriten-Abgleich kann kalt einige Sekunden dauern, und so lange soll niemand auf das Programm warten.
DAYS = {}  # Tagesbeginn → (Abrufzeit, Sendungen, Fortsetzungen vom Vortag)
DAYS_KEEP, DAYS_MAX = 600, 3
DAYS_LOCK = threading.Lock()  # kalter Cache: nur eine Abfrage lädt den Tag, die anderen warten darauf


def remember_day(start, events, carry):
    DAYS[start] = (time.time(), events, carry)
    for k in sorted(DAYS, key=lambda k: DAYS[k][0])[:-DAYS_MAX]:
        DAYS.pop(k, None)


def epg_marks(app, start, what):
    """Kennzeichen der Sendungen eines Tages: [[Sender, Beginn, Wert], …] – nur Sendungen, die eines haben.
    Über Sender und Beginn, nicht die Kennung: archivierte Sendungen können die Kennung einer anderen tragen.
    what: planned (zur Aufnahme geplant), season ([Staffel, Folge]), fav ([Stichwörter, Farbe])."""
    start = day_start(int(start) if start else time.time())
    got = DAYS.get(start)
    if not got or time.time() - got[0] > DAYS_KEEP:
        with DAYS_LOCK:
            got = DAYS.get(start)  # inzwischen von einer anderen Abfrage geladen?
            if not got or time.time() - got[0] > DAYS_KEEP:
                epg_day(app.tvh, app.posters, app.archive, start)
                got = DAYS[start]
    _t, events, carry = got
    if what == 'planned':
        is_planned = planned_check(app.tvh)
        out = [[e['channelUuid'], e['start'], True] for e in events + carry if is_planned(e)]
    elif what == 'season':
        evs = [dict(e) for e in events]
        app.seasons.attach(evs)
        out = [[e['channelUuid'], e['start'], e['se']] for e in evs if e.get('se')]
    elif what == 'fav':
        evs = [dict(e) for e in events]
        app.favorites.used = time.time()
        app.favorites.marks(evs)
        out = [[e['channelUuid'], e['start'], [e['fav'], e.get('favc')]] for e in evs if e.get('fav')]
    else:
        raise ValueError('what')
    return {'start': start, 'what': what, 'marks': out}


def epg_search(tvh, query, fulltext=False):
    """Sucht im ganzen EPG (alle Tage) nach Titel – mit fulltext auch in Untertitel und Beschreibung."""
    query = (query or '').strip()
    if len(query) < 2:
        raise ValueError(_('srv.min2'))
    params = {'title': query, 'limit': 500}
    if fulltext:
        params['fulltext'] = 1
    res = tvh.call('epg/events/grid', **params)
    events = event_rows(tvh, res.get('entries', []))
    return {'query': query, 'total': res.get('totalCount', len(events)), 'events': events}


def event_rows(tvh, entries, chans=None):
    """Künftige (und laufende) Sendungen für Trefferlisten: Felder, Senderlogo, gekürzte Beschreibung, geplant?"""
    is_planned = planned_check(tvh)
    chans = chans if chans is not None else tvh.call('channel/grid', limit=100000, all=1).get('entries', [])
    icons = {c['uuid']: icon_url(c) for c in chans}
    now = time.time()
    events = []
    for e in entries:
        if e.get('stop', 0) <= now:
            continue
        ev = {k: e.get(k) for k in EVENT_FIELDS + ('channelName',)}
        ev['icon'] = icons.get(e.get('channelUuid'), '')
        ev['description'] = shorten(ev.get('description'), 300)
        ev['planned'] = is_planned(e)
        events.append(ev)
    events.sort(key=lambda e: e['start'])
    return events


def epg_channel(tvh, posters, uuid):
    """Programm eines Senders: alle laufenden und kommenden Sendungen (Live-TV: Klick aufs Logo, Live-Player) –
    mit Bild für jede Sendung (nicht nur lange wie im Programm); noch gesuchte kommen über /api/posters nach."""
    chans = tvh.call('channel/grid', limit=100000, all=1).get('entries', [])
    c = next((x for x in chans if x['uuid'] == uuid), None)
    if not c:
        raise ValueError(_('chn.unknown'))
    res = tvh.call('epg/events/grid', channel=uuid, limit=2000)
    events = [e for e in event_rows(tvh, res.get('entries', []), chans) if e.get('channelUuid') == uuid]
    pending = attach(posters, events, min_duration=0, lookup=False)  # gesucht wird, was ins Bild scrollt
    return {'channel': {'uuid': uuid, 'name': c.get('name') or '', 'number': c.get('number') or 0, 'icon': icon_url(c)},
            'events': events, 'posters_pending': pending}


def load_event(tvh, archive, event_id, channel=None, start=None):
    """Eine Sendung nach Kennung – aus TVHeadend, sonst aus dem Archiv. Nach einem Neustart vergibt TVHeadend
    die Kennungen neu; eine archivierte Sendung trägt dann die Kennung einer ganz anderen. Mit Sender und
    Startzeit wird deshalb geprüft, ob es wirklich dieselbe ist, und im Archiv danach gesucht."""
    res = tvh.call('epg/events/load', eventId=int(event_id)).get('entries') or []
    if res and channel and start and (res[0].get('channelUuid'), res[0].get('start')) != (channel, int(start)):
        res = []
    if res:
        return res[0]
    old = archive.at(channel, start) if channel and start else archive.find(event_id)
    return dict(old, archived=True) if old else None


def event_detail(tvh, posters, archive, event_id, channel=None, start=None):
    ev = load_event(tvh, archive, event_id, channel, start)
    if not ev:  # schon vorbei und auch nicht im Archiv
        raise ValueError(_('srv.event_gone'))
    res = [ev]
    attach(posters, res, min_duration=0, urgent=True)  # beim Öffnen für jede Sendung, sofort
    ev = res[0]
    dvr = None if ev.get('archived') else _dvr_for(upcoming_entries(tvh), ev)
    ev['dvr'] = dvr and {k: dvr.get(k) for k in ('uuid', 'autorec', 'enabled', 'sched_status')}
    return ev


def episode_key(title, subtitle):
    """(Titel, Episode) normalisiert – Episode ist der Untertitel, wenn er ein Folgenname ist, sonst ''.
    „Komödie, USA 1962“ ist kein Episodenname, sondern Genre/Land/Jahr – dann zählt nur der Titel."""
    t = _norm(title)
    first = (subtitle or '').split('\n')[0]
    sub = _norm(first)
    genre_line = re.match(r'^[^,]{2,40}, [^,]{1,30} (19|20)\d\d\b', first)
    return t, (sub if sub and sub != t and not genre_line else '')


def repeats(tvh, archive, event_id, channel=None, start=None):
    """Weitere Ausstrahlungen einer Sendung in den kommenden Tagen und frühere aus dem Archiv. Hat sie
    einen eigenen Untertitel (Episode), müssen Titel und Untertitel passen, sonst genügt der gleiche Titel."""
    ev = load_event(tvh, archive, event_id, channel, start)
    if not ev:
        raise ValueError(_('srv.event_not_found'))
    title, episode = episode_key(ev.get('title'), ev.get('subtitle'))
    now = time.time()
    is_planned = planned_check(tvh)
    hits = []
    for e in tvh.call('epg/events/grid', title=ev.get('title') or '', limit=500).get('entries', []):
        same = (e.get('channelUuid'), e.get('start')) == (ev.get('channelUuid'), ev.get('start'))
        if same or e.get('start', 0) <= now or _norm(e.get('title')) != title:
            continue
        if episode and _norm((e.get('subtitle') or '').split('\n')[0]) != episode:
            continue
        hits.append({'eventId': e['eventId'], 'title': e.get('title'), 'subtitle': e.get('subtitle') or '',
                     'channelName': e.get('channelName'), 'channelUuid': e.get('channelUuid'),
                     'start': e['start'], 'stop': e['stop'], 'hd': e.get('hd'),
                     'planned': is_planned(e)})
    hits.sort(key=lambda e: e['start'])
    past = []
    for e in archive.by_title(ev.get('title') or '', now):
        if (e.get('channelUuid'), e.get('start')) == (ev.get('channelUuid'), ev.get('start')):
            continue
        if episode and _norm((e.get('subtitle') or '').split('\n')[0]) != episode:
            continue
        past.append({k: e.get(k) for k in ('eventId', 'title', 'subtitle', 'channelName', 'channelUuid', 'start',
                                            'stop', 'hd')})
    return {'title': ev.get('title'), 'episode': bool(episode), 'repeats': hits, 'past': past}


def poster_status(posters, keys, urgent=False):
    return {k: posters.get(k, urgent) for k in keys[:500] if isinstance(k, str)}


def _minutes(v):
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', str(v or ''))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def event_filter(conf, chans):
    """Prüffunktion für Sendungen nach den Filtern einer Serienaufnahme (auch für Favoriten): Sender
    („channel“ oder Liste „channels“), Sender-Tag, Wochentage, Startzeitfenster (auch über Mitternacht),
    Mindest-/Höchstdauer und Genre. Der Titel wird getrennt geprüft."""
    one = [conf['channel']] if conf.get('channel') else []
    allowed = set(conf.get('channels') or one)
    in_tag = {c['uuid'] for c in chans if conf.get('tag') in (c.get('tags') or [])}
    lo, hi = _minutes(conf.get('start')), _minutes(conf.get('start_window'))
    days = set(conf.get('weekdays') or range(1, 8))
    mind, maxd = int(conf.get('minduration') or 0), int(conf.get('maxduration') or 0)
    ctype = int(conf.get('content_type') or 0)

    def ok(e):
        if allowed and e.get('channelUuid') not in allowed:
            return False
        if conf.get('tag') and e.get('channelUuid') not in in_tag:
            return False
        t = datetime.fromtimestamp(e['start'])
        if t.isoweekday() not in days:
            return False
        m = t.hour * 60 + t.minute
        if lo is not None and hi is not None:
            if not (lo <= m <= hi if lo <= hi else m >= lo or m <= hi):  # Fenster über Mitternacht
                return False
        elif lo is not None and m < lo or hi is not None and m > hi:
            return False
        dur = e['stop'] - e['start']
        if mind and dur < mind or maxd and dur > maxd:
            return False
        return not ctype or any(g >> 4 == ctype >> 4 for g in e.get('genre') or [])
    return ok


def check_uuid(uuid):
    if not re.fullmatch(r'[0-9a-f]{32}', uuid or ''):
        raise ValueError(_('srv.bad_id'))
    return uuid

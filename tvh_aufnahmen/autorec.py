"""Serienaufnahmen (Autorec): Liste, Formular aus der Klassenbeschreibung von TVHeadend, Vorschau der
getroffenen Sendungen, speichern und löschen."""
import json
import re
import time

from .epg import check_uuid, event_filter, planned_check, upcoming_entries
from .epg_archive import norm_title as _norm
from .i18n import _


def resolve_enum(tvh, enum):
    """Auswahlliste als [{key, val}] – feste Listen aus der Klassenbeschreibung oder per API."""
    if isinstance(enum, dict) and enum.get('type') == 'api':
        enum = tvh.call(enum['uri'], **(enum.get('params') or {})).get('entries', [])
    return [x if isinstance(x, dict) else {'key': x, 'val': x} for x in enum]


def class_form(tvh, name):
    """Formularbeschreibung einer TVHeadend-Klasse (z. B. dvrautorec) mit allen Auswahllisten."""
    if not re.fullmatch(r'\w+', name or ''):
        raise ValueError(_('srv.bad_class'))
    props = []
    for p in tvh.call('idnode/class', name=name).get('props', []):
        if p.get('rdonly') or p.get('noui'):
            continue
        prop = {k: p.get(k) for k in ('id', 'type', 'caption', 'description', 'default', 'list',
                                      'advanced', 'expert', 'hidden') if k in p}
        if p.get('enum') is not None:
            prop['enum'] = resolve_enum(tvh, p['enum'])
            keys = [x['key'] for x in prop['enum']]
            # Listen aus der API (Sender, Tags, Profile) haben keinen leeren Eintrag – leer heißt bei TVHeadend
            # aber „beliebig“ (z. B. Serienaufnahme auf allen Sendern)
            # (beim Profil nicht: dort steht der Standard schon als eigener Eintrag)
            if (isinstance(p['enum'], dict) and not prop.get('list') and p['id'] != 'config_name'
                    and not any(k in ('', 0, None) for k in keys)):
                prop['enum'].insert(0, {'key': '', 'val': _('form.any')})
            for x in prop['enum']:
                if x['key'] in ('', 0) and x['val'] == '':  # z. B. Genre: leerer Eintrag = beliebig
                    x['val'] = _('form.any')
            # z. B. Startzeit: Standard „Any“, die Liste beginnt aber übersetzt mit „Beliebig“
            if not prop.get('list') and prop.get('default') not in keys and keys and isinstance(keys[0], str):
                prop['enum'][0] = {'key': prop.get('default'), 'val': prop['enum'][0]['val']}
        props.append(prop)
    return {'class': name, 'props': props}


def autorecs(tvh):
    chans = {c['uuid']: c.get('name') or '' for c in tvh.call('channel/grid', limit=100000, all=1).get('entries', [])}
    tags = {t['uuid']: t['name'] for t in tvh.call('channeltag/grid', limit=1000, all=1).get('entries', [])}
    counts = {}
    for e in upcoming_entries(tvh):
        if e.get('autorec'):
            counts[e['autorec']] = counts.get(e['autorec'], 0) + 1
    out = []
    for a in tvh.call('dvr/autorec/grid', limit=100000).get('entries', []):
        out.append(dict(a, channelname=chans.get(a.get('channel'), ''), tagname=tags.get(a.get('tag'), ''),
                        planned=counts.get(a['uuid'], 0)))
    out.sort(key=lambda a: (a.get('name') or a.get('title') or '').lower())
    return {'autorecs': out}


def autorec_preview(tvh, conf, limit=300):
    """Welche Sendungen der Programmdaten würde diese Serienaufnahme treffen? Nachgebaut nach den Regeln von
    TVHeadend: Titel als regulärer Ausdruck (ohne Groß-/Kleinschreibung, mit „Volltext“ auch Untertitel und
    Beschreibung), Sender, Sender-Tag, Startzeitfenster, Wochentage, Dauer und Genre."""
    try:
        rx = re.compile(conf.get('title') or '', re.I)
    except re.error as e:
        raise ValueError(_('srv.bad_regex', err=e))
    if not (conf.get('title') or conf.get('channel') or conf.get('tag') or conf.get('content_type')):
        raise ValueError(_('srv.autorec_too_wide'))
    ok = event_filter(conf, tvh.call('channel/grid', limit=100000, all=1).get('entries', []))
    is_planned = planned_check(tvh)
    # Schon aufgenommene Folgen (Titel + Untertitel) – die überspringt TVHeadend je nach Duplikat-Einstellung
    done = {(_norm(e.get('disp_title')), _norm((e.get('disp_subtitle') or '').split('\n')[0]))
            for e in tvh.call('dvr/entry/grid_finished', limit=100000).get('entries', [])}
    now = time.time()
    hits = []
    for e in tvh.call('epg/events/grid', limit=100000).get('entries', []):
        if e.get('stop', 0) <= now:
            continue
        text = e.get('title') or ''
        if conf.get('fulltext'):
            text = ' '.join(filter(None, [text, e.get('subtitle'), e.get('summary'), e.get('description')]))
        if conf.get('title') and not rx.search(text) or not ok(e):
            continue
        hits.append({'eventId': e['eventId'], 'title': e.get('title') or '',
                     'subtitle': (e.get('subtitle') or '').split('\n')[0],
                     'channelName': e.get('channelName') or '', 'start': e['start'], 'stop': e['stop'],
                     'planned': is_planned(e),
                     'recorded': (_norm(e.get('title')), _norm((e.get('subtitle') or '').split('\n')[0])) in done})
    hits.sort(key=lambda h: h['start'])
    return {'count': len(hits), 'hits': hits[:limit]}


def autorec_load(tvh, uuid):
    res = tvh.call('idnode/load', uuid=check_uuid(uuid)).get('entries') or []
    if not res:
        raise ValueError(_('srv.autorec_not_found'))
    return {p['id']: p.get('value') for p in res[0]['params']}


def autorec_save(tvh, conf):
    conf = dict(conf)
    uuid = conf.pop('uuid', None)
    if uuid:
        tvh.call('idnode/save', node=json.dumps(dict(conf, uuid=check_uuid(uuid))))
        return {'uuid': uuid}
    if not (conf.get('title') or conf.get('channel') or conf.get('tag') or conf.get('content_type')):
        raise ValueError(_('srv.autorec_too_wide'))
    res = tvh.call('dvr/autorec/create', conf=json.dumps(conf))
    if not res.get('uuid'):
        raise ValueError(_('srv.autorec_not_created'))
    return {'uuid': res['uuid']}


def autorec_delete(tvh, uuid):
    tvh.call('idnode/delete', uuid=check_uuid(uuid))
    return {'deleted': uuid}

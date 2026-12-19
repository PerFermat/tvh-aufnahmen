"""Aufnahmen planen: einzeln aus dem Programm oder von Hand, Tuner-Konflikte mit Ausweichterminen,
geplante Aufnahmen ansehen, bearbeiten, überspringen und löschen."""
import json
import time

from .epg import check_uuid, repeats, upcoming_entries
from .i18n import _


def record_event(tvh, event_id, config_uuid=''):
    res = tvh.call('dvr/entry/create_by_event', event_id=int(event_id), config_uuid=config_uuid or '')
    uuids = res.get('uuid') or []
    if not uuids:
        raise ValueError(_('srv.rec_not_created'))
    uuid = uuids[0] if isinstance(uuids, list) else uuids
    c = conflicts(tvh)
    return {'uuid': uuid, 'conflict': next((g for g in c['groups'] if uuid in g['uuids']), None), 'tuners': c['tuners']}


def record_manual(tvh, lang, req):
    """Aufnahme von Hand: fester Sender, Titel und Zeitraum (ohne Programmdaten)."""
    title = (req.get('title') or '').strip()
    start, stop = int(req.get('start') or 0), int(req.get('stop') or 0)
    if not title:
        raise ValueError(_('srv.need_title'))
    if not req.get('channel'):
        raise ValueError(_('srv.need_channel'))
    if stop <= start:
        raise ValueError(_('srv.end_after_start'))
    if stop <= time.time():
        raise ValueError(_('srv.end_in_past'))
    if stop - start > 12 * 3600:
        raise ValueError(_('srv.too_long'))
    conf = {'enabled': True, 'channel': req['channel'], 'start': start, 'stop': stop, 'title': {lang: title},
            'comment': 'von Hand angelegt', 'start_extra': max(0, int(req.get('start_extra') or 0)),
            'stop_extra': max(0, int(req.get('stop_extra') or 0))}
    if (req.get('subtitle') or '').strip():
        conf['subtitle'] = {lang: req['subtitle'].strip()}
    if req.get('config'):
        conf['config_name'] = req['config']
    uuid = tvh.call('dvr/entry/create', conf=json.dumps(conf)).get('uuid')
    if not uuid:
        raise ValueError(_('srv.manual_not_created'))
    c = conflicts(tvh)
    return {'uuid': uuid, 'conflict': next((g for g in c['groups'] if uuid in g['uuids']), None), 'tuners': c['tuners']}


def tuner_context(tvh):
    """Grundlage der Konfliktprüfung: Transponder (Mux) je Sender, Netz je Mux, DVB-Tuner und Grenzen der IPTV-Netze.
    Bei IPTV ist jeder Sender ein eigener Mux; wie viele gleichzeitig gehen, steht im Netz („Maximum # input
    streams“, max_streams – 0 = unbegrenzt), nicht in der Zahl der Eingänge."""
    inputs = tvh.call('status/inputs').get('entries', [])
    tuners = len([i for i in inputs if not str(i.get('input') or '').upper().startswith('IPTV')]) or 1
    nets = tvh.call('mpegts/network/grid', limit=1000).get('entries', [])
    limits = {n['uuid']: int(n.get('max_streams') or 0) for n in nets if 'max_streams' in n}
    names = {n['uuid']: n.get('networkname') or '' for n in nets if n['uuid'] in limits}
    mux_net = {m['uuid']: m.get('network_uuid')
               for m in tvh.call('mpegts/mux/grid', limit=100000).get('entries', [])} if limits else {}
    svc_mux = {s['uuid']: s.get('multiplex_uuid') for s in
               tvh.call('mpegts/service/grid', limit=100000, all=1).get('entries', [])}
    chan_mux = {c['uuid']: next((svc_mux.get(u) for u in c.get('services', []) if svc_mux.get(u)), c['uuid'])
                for c in tvh.call('channel/grid', limit=100000, all=1).get('entries', [])}
    return {'tuners': tuners, 'chan_mux': chan_mux, 'mux_net': mux_net, 'limits': limits, 'names': names}


def conflicts(tvh, entries=None, ctx=None):
    """Zeiten, in denen mehr Transponder gleichzeitig gebraucht werden, als es Tuner gibt – bzw. bei IPTV mehr
    Streams, als das Netz erlaubt. Mehrere Sender auf demselben Transponder teilen sich einen Tuner.
    Vor- und Nachlauf zählen mit."""
    entries = upcoming_entries(tvh) if entries is None else entries
    ctx = ctx or tuner_context(tvh)
    tuners, chan_mux, mux_net, limits = ctx['tuners'], ctx['chan_mux'], ctx['mux_net'], ctx['limits']
    span = lambda e: (e.get('start_real') or e.get('start') or 0, e.get('stop_real') or e.get('stop') or 0)  # noqa: E731
    active = [e for e in entries if e.get('enabled', True) is not False]
    groups = []
    for t in sorted({span(e)[0] for e in active}):
        now = [e for e in active if span(e)[0] <= t < span(e)[1]]
        pools = {}  # None = DVB-Tuner, sonst IPTV-Netz → (Muxe, Aufnahmen)
        for e in now:
            mux = chan_mux.get(e.get('channel'), e.get('channel'))
            net = mux_net.get(mux)
            p = pools.setdefault(net if net in limits else None, (set(), []))
            p[0].add(mux)
            p[1].append(e)
        for net, (muxes, es) in pools.items():
            limit = tuners if net is None else limits[net]
            if not limit or len(muxes) <= limit:  # IPTV mit 0: unbegrenzt
                continue
            uu = sorted(e['uuid'] for e in es)
            if not any(g['uuids'] == uu for g in groups[-len(pools):]):
                g = {'start': t, 'uuids': uu, 'titles': [e.get('disp_title') or '' for e in es], 'muxes': len(muxes),
                     'limit': limit}
                if net is not None:
                    g['network'] = ctx.get('names', {}).get(net) or ''
                groups.append(g)
    return {'tuners': tuners, 'groups': groups, 'uuids': sorted({u for g in groups for u in g['uuids']})}


def upcoming(tvh):
    out = []
    for e in upcoming_entries(tvh):
        out.append({k: e.get(k) for k in ('uuid', 'disp_title', 'disp_subtitle', 'channelname', 'start', 'stop',
                                          'start_real', 'stop_real', 'sched_status', 'status', 'autorec',
                                          'autorec_caption', 'enabled', 'config_name', 'broadcast')})
    out.sort(key=lambda e: e.get('start') or 0)
    c = conflicts(tvh)
    for e in out:
        e['conflict'] = e['uuid'] in c['uuids']
    return {'upcoming': out, 'tuners': c['tuners'], 'conflicts': c['groups']}


def alternatives(tvh, archive, uuid):
    """Ausweichtermine für eine geplante Aufnahme: weitere Ausstrahlungen derselben Sendung (siehe repeats),
    jeweils mit der Angabe, ob sie mit den übrigen Aufnahmen ohne Konflikt aufgenommen werden könnten."""
    entries = upcoming_entries(tvh)
    entry = next((e for e in entries if e['uuid'] == check_uuid(uuid)), None)
    if not entry:
        raise ValueError(_('srv.not_scheduled'))
    if not entry.get('broadcast'):
        return {'title': entry.get('disp_title'), 'alternatives': []}
    pre = (entry.get('start') or 0) - (entry.get('start_real') or entry.get('start') or 0)
    post = (entry.get('stop_real') or entry.get('stop') or 0) - (entry.get('stop') or 0)
    others = [e for e in entries if e['uuid'] != entry['uuid']]
    ctx = tuner_context(tvh)
    out = []
    for r in repeats(tvh, archive, entry['broadcast'])['repeats']:
        if r['planned']:
            continue
        probe = {'uuid': '-', 'channel': r['channelUuid'], 'start_real': r['start'] - pre,
                 'stop_real': r['stop'] + post,
                 'disp_title': r['title']}
        clash = [g for g in conflicts(tvh, others + [probe], ctx)['groups'] if '-' in g['uuids']]
        out.append(dict(r, free=not clash, clash=sorted({t for g in clash for t in g['titles'] if t != r['title']})))
    return {'title': entry.get('disp_title'), 'alternatives': out}


def move_recording(tvh, uuid, event_id):
    """Aufnahme auf eine andere Ausstrahlung verlegen: neue anlegen (gleiches Profil), die alte löschen –
    stammt sie aus einer Serienaufnahme, wird sie nur abgeschaltet, sonst legt die Serienaufnahme sie neu an."""
    entry = next((e for e in upcoming_entries(tvh) if e['uuid'] == check_uuid(uuid)), None)
    if not entry:
        raise ValueError(_('srv.not_scheduled'))
    if entry.get('sched_status') == 'recording':
        raise ValueError(_('srv.already_recording'))
    res = record_event(tvh, event_id, entry.get('config_name') or '')
    if entry.get('autorec'):
        tvh.call('idnode/save', node=json.dumps({'uuid': entry['uuid'], 'enabled': False}))
    else:
        tvh.call('idnode/delete', uuid=entry['uuid'])
    return res


def upcoming_cancel(tvh, uuid):
    """Einen geplanten Termin löschen; eine laufende Aufnahme wird gestoppt (Datei bleibt)."""
    uuid = check_uuid(uuid)
    entry = next((e for e in upcoming_entries(tvh) if e['uuid'] == uuid), None)
    if not entry:
        raise ValueError(_('srv.not_scheduled'))
    if entry.get('sched_status') == 'recording':
        tvh.call('dvr/entry/stop', uuid=uuid)
        return {'stopped': uuid}
    return {_cancel(tvh, entry): uuid}


def _cancel(tvh, entry):
    """Geplanten (noch nicht laufenden) Termin entfernen: einzeln geplant → löschen; Termin einer Serienaufnahme →
    abschalten – gelöscht würde die Serienaufnahme ihn gleich wieder anlegen, abgeschaltet bleibt er übersprungen."""
    if entry.get('autorec'):
        tvh.call('idnode/save', node=json.dumps({'uuid': entry['uuid'], 'enabled': False}))
        return 'disabled'
    tvh.call('idnode/delete', uuid=entry['uuid'])  # geplant, noch keine Datei
    return 'deleted'


def _selected(tvh, uuids):
    want = {check_uuid(u) for u in uuids or []}
    if not want:
        raise ValueError(_('srv.not_scheduled'))
    return [e for e in upcoming_entries(tvh) if e['uuid'] in want]


def upcoming_bulk_cancel(tvh, uuids):
    """Mehrere Termine auf einmal: Einzelaufnahmen löschen, Termine von Serienaufnahmen abschalten. Laufende
    Aufnahmen bleiben (stoppen nur einzeln)."""
    out = {'deleted': 0, 'disabled': 0, 'running': 0}
    for e in _selected(tvh, uuids):
        if e.get('sched_status') == 'recording':
            out['running'] += 1
        elif e.get('autorec') and e.get('enabled', True) is False:
            continue  # schon übersprungen
        else:
            out[_cancel(tvh, e)] += 1
    return out


def upcoming_bulk_enable(tvh, uuids):
    """Übersprungene Termine wieder aufnehmen."""
    n = 0
    for e in _selected(tvh, uuids):
        if e.get('enabled', True) is False:
            tvh.call('idnode/save', node=json.dumps({'uuid': e['uuid'], 'enabled': True}))
            n += 1
    return {'enabled': n}


def upcoming_bulk_save(tvh, uuids, fields):
    """Dieselben Werte (aus UPCOMING_EDIT, z. B. Nachlauf, Profil, Ordner) in mehrere Termine schreiben."""
    node = {k: v for k, v in (fields or {}).items() if k in UPCOMING_EDIT}
    if not node:
        raise ValueError(_('srv.nothing_selected'))
    n = 0
    for e in _selected(tvh, uuids):
        tvh.call('idnode/save', node=json.dumps(dict(node, uuid=e['uuid'])))
        n += 1
    return {'saved': n}


# Was sich an einem geplanten Termin ändern lässt (Titel und Zeiten nicht – die kommen aus dem Programm)
UPCOMING_EDIT = ('directory', 'config_name', 'pri', 'start_extra', 'stop_extra', 'retention', 'removal', 'comment')


def _upcoming_check(tvh, uuid):
    uuid = check_uuid(uuid)
    if not any(e['uuid'] == uuid for e in upcoming_entries(tvh)):
        raise ValueError(_('srv.not_scheduled'))
    return uuid


def upcoming_load(tvh, uuid):
    """Die änderbaren Werte eines geplanten Termins."""
    res = tvh.call('idnode/load', uuid=_upcoming_check(tvh, uuid)).get('entries') or []
    if not res:
        raise ValueError(_('srv.not_scheduled'))
    return {p['id']: p.get('value') for p in res[0]['params'] if p['id'] in UPCOMING_EDIT}


def upcoming_save(tvh, req):
    """Geplanten Termin ändern, z. B. den Ordner. Nur die Felder aus UPCOMING_EDIT."""
    node = {k: v for k, v in req.items() if k in UPCOMING_EDIT}
    node['uuid'] = _upcoming_check(tvh, req.get('uuid'))
    tvh.call('idnode/save', node=json.dumps(node))
    return {'uuid': node['uuid']}


def upcoming_enable(tvh, uuid):
    """Einen übersprungenen Termin einer Serienaufnahme wieder aufnehmen."""
    uuid = check_uuid(uuid)
    if not any(e['uuid'] == uuid for e in upcoming_entries(tvh)):
        raise ValueError(_('srv.not_scheduled'))
    tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'enabled': True}))
    return {'enabled': uuid}

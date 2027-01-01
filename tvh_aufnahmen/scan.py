"""Sendersuchlauf: neu scannen, neue TV-Sender finden und anlegen, Sender löschen, die es nicht mehr gibt.
Ausgewertet werden alle freien und verschlüsselten Dienste; Sprache und Verschlüsselung filtert die
Oberfläche. Das Ergebnis wird je Suchlauf zwischengespeichert (die Tonspuren abzufragen dauert)."""
import json
import os
import re
import time

from . import onair
from .i18n import _
from .tvh import running_recordings

TV_TYPES = {1, 17, 22, 25, 31, 32}  # SD, MPEG2-HD, AVC-SD, AVC-HD, HEVC, HEVC-UHD
VIDEO = {'MPEG2VIDEO', 'H264', 'HEVC'}
AUDIO = {'MPEG2AUDIO', 'AC3', 'EAC3', 'AAC', 'MP4A'}
# ISO 639-2: bibliografische Codes (z. B. „ger“) auf die terminologischen („deu“) abbilden, damit beide zusammenfallen
B2T = {'ger': 'deu', 'fre': 'fra', 'dut': 'nld', 'chi': 'zho', 'cze': 'ces', 'gre': 'ell', 'per': 'fas', 'rum': 'ron',
       'slo': 'slk', 'alb': 'sqi', 'arm': 'hye', 'baq': 'eus', 'bur': 'mya', 'geo': 'kat', 'ice': 'isl', 'mac': 'mkd',
       'mao': 'mri', 'may': 'msa', 'tib': 'bod', 'wel': 'cym', 'scc': 'srp', 'scr': 'hrv'}
CACHE = {}  # Zeitpunkt des Suchlaufs -> Auswertung der Dienste


def lang_code(code):
    code = (code or '').strip().lower()[:3]
    if code in ('und', 'zxx', 'mis'):  # unbestimmt, kein Sprachinhalt – wie ohne Angabe
        return ''
    return B2T.get(code, code)
# Testkanäle und Altlasten, die Betreiber parallel ausstrahlen
JUNK = re.compile(r'sendersuchlauf|astra demo|^alt_|_alt$|^\.|\btest\b|^tmp|^dummy|^service \d+$|^\d+$', re.I)
ADULT = re.compile(r'sex|erotik|babes|babestation|dates? tv|treff tv|girls tv', re.I)
# TVHeadend aktualisiert last_seen nur grob (höchstens etwa täglich) – deshalb mit Spielraum vergleichen
SEEN_SLACK = 2 * 86400
MISSING = 2  # „Automatische Überprüfung“: fehlt in PAT/SDT – TVHeadend schaltet den Dienst dann ab
# Ohne Eintrag im Senderverzeichnis (SDT) gibt TVHeadend einem Dienst nur einen Platzhalternamen – steht er noch in
# der PAT, bleibt er eingeschaltet, sendet aber meist nichts mehr (so z. B. ein eingestellter ORF-Sender)
NONAME = re.compile(r'^Service \d+$')
STAMP = os.path.expanduser('~/.cache/tvh-aufnahmen/scan-start')


def grid(tvh, path):
    return tvh.call(path, limit=100000, all=1).get('entries', [])


def scan_started():
    try:
        with open(STAMP) as f:
            return int(f.read())
    except (OSError, ValueError):
        return 0


def scan_start(tvh):
    nets = [n['uuid'] for n in grid(tvh, 'mpegts/network/grid')]
    if not nets:
        raise ValueError(_('srv.no_network'))
    os.makedirs(os.path.dirname(STAMP), exist_ok=True)
    with open(STAMP, 'w') as f:
        f.write(str(int(time.time())))
    tvh.call('mpegts/network/scan', uuid=json.dumps(nets))
    return scan_status(tvh)


def scan_status(tvh):
    t0 = scan_started()
    muxes = grid(tvh, 'mpegts/mux/grid')
    queued = sum(n.get('scanq_length') or 0 for n in grid(tvh, 'mpegts/network/grid'))
    active = sum(1 for m in muxes if m.get('scan_state') in (2, 3))  # 2 = wartet, 3 = läuft
    # Erfolgreich gescannt: neues Datum. Ohne Empfang setzt TVHeadend kein neues Datum, nur das Ergebnis
    # „fehlgeschlagen“.
    done = sum(1 for m in muxes if t0 and (m.get('scan_last') or 0) >= t0)
    failed = sorted({m['name'] for m in muxes if m.get('scan_result') == 2 and (m.get('scan_last') or 0) < t0})
    running = bool(t0) and (queued > 0 or active > 0)
    # Wartet der Suchlauf (nichts aktiv, aber Warteschlange voll), sind meist alle Tuner mit Aufnahmen belegt –
    # TVHeadend gibt Aufnahmen Vorrang. Dann sagen, welche und bis wann.
    waiting = []
    if running and not active:
        waiting = [{'title': e.get('disp_title') or '', 'channel': e.get('channelname') or '',
                    'stop': e.get('stop_real') or e.get('stop')}
                   for e in running_recordings(tvh)]
    if t0 and not running:
        onair.start(tvh, t0)  # Suchlauf fertig: senden die Sender noch?
    return {'started': t0, 'onair': onair.status(t0), 'muxes': len(muxes), 'scanned': done, 'queued': queued, 'active': active,
            'running': running, 'failed': failed, 'waiting': waiting}


def scan_cancel(tvh):
    """Suchlauf abbrechen: Transponder, die noch warten oder gerade gescannt werden, auf „inaktiv“ setzen."""
    for m in grid(tvh, 'mpegts/mux/grid'):
        if m.get('scan_state') in (1, 2, 3):
            tvh.call('idnode/save', node=json.dumps({'uuid': m['uuid'], 'scan_state': 0}))
    return scan_status(tvh)


def alive(s, fresh):
    """Wird der Dienst noch ausgestrahlt? last_seen allein reicht nicht: TVHeadend setzt es auch für Dienste,
    die es als „fehlt in PAT/SDT“ abschaltet, und für solche, die nur noch ohne Namen in der PAT stehen."""
    return ((s.get('last_seen') or 0) >= fresh and s.get('auto') != MISSING and bool(s.get('enabled'))
            and not NONAME.match(s.get('svcname') or ''))


def base_name(name):
    return re.sub(r'\s+(hd|uhd|sd)$', '', (name or '').lower().strip())


def stream_keys(tvh, svcs):
    """Kennung eines Dienstes unabhängig vom Transponder-Eintrag: (ONID, TSID, SID). TVHeadend legt denselben
    Transponder manchmal mehrfach an (z. B. 12662.75H und 12663H) – dann gibt es denselben Sender als mehrere
    Dienste. Wechselt ein Sender den Transponder, ändern sich TSID bzw. SID; er bleibt also ein eigener Dienst."""
    mux = {m['uuid']: (m.get('onid'), m.get('tsid')) for m in grid(tvh, 'mpegts/mux/grid')}
    keys = {}
    for u, s in svcs.items():
        onid, tsid = mux.get(s.get('multiplex_uuid'), (None, None))
        if tsid is not None and s.get('sid') is not None:
            keys[u] = (onid, tsid, s['sid'])
    return keys


def maybe_new(s, t0):
    """Fernsehdienst ohne Sender, den TVHeadend beim Suchlauf gesehen hat (ob er sendet, prüft onair.py)."""
    name = (s.get('svcname') or '').strip()
    return bool(not s.get('channel') and s.get('dvb_servicetype') in TV_TYPES and name and not JUNK.search(name)
                and (s.get('last_seen') or 0) >= t0 - SEEN_SLACK and s.get('auto') != MISSING)


def candidates(tvh, t0, chans, svcs, cache=True):
    """Alle TV-Dienste ohne Sender, die beim Suchlauf gesehen wurden, mit Sprache und Verschlüsselung.
    Gruppe: new (neu), other (andere Fassung eines vorhandenen Senders), unknown (Tonspur ohne Sprache),
    adult (Erotik/Kontakt)."""
    stand = (t0, onair.load()['at'])  # nach der Prüfung, ob die Sender noch senden, neu auswerten
    cache = cache and not onair.status(t0)['running']
    if cache and stand in CACHE:
        return CACHE[stand]
    names = {(c.get('name') or '').lower() for c in chans} | {base_name(c.get('name')) for c in chans}
    # Regional- oder Länderfassung eines vorhandenen Senders: gleiches erstes Wort („WDR HD Aachen“ zu
    # „WDR HD Köln“, „SAT.1 Bayern“, „RTL Austria“)
    first = lambda n: (n or '').lower().split(' ')[0]
    firsts = {first(c.get('name')) for c in chans if len(first(c.get('name'))) >= 2}
    # Derselbe Dienst über einen doppelten Transponder-Eintrag: gibt es dafür schon einen Sender, überspringen
    keys = stream_keys(tvh, svcs)
    taken = {keys[u] for u, s in svcs.items() if s.get('channel') and u in keys}
    items, seen, seen_keys = [], set(), set()
    for s in sorted(svcs.values(), key=lambda s: -(s.get('dvb_servicetype') or 0)):  # HD-Fassung zuerst
        name = (s.get('svcname') or '').strip()
        enc = bool(s.get('encrypted'))
        key = keys.get(s['uuid'])
        if (not maybe_new(s, t0) or onair.gone(t0, s) or (name.lower(), enc) in seen
                or key and (key in taken or key in seen_keys)):
            continue
        streams = tvh.call('service/streams', uuid=s['uuid']).get('streams', [])
        video = [x for x in streams if x.get('type') in VIDEO]
        langs = [lang_code(x.get('language')) for x in streams if x.get('type') in AUDIO]
        if not video or not langs:
            continue  # gerade kein Bild oder Ton (z. B. Sendepause) – nicht sicher genug
        main = next((l for l in langs if l), '')
        if ADULT.search(name):
            group = 'adult'
        elif not main:
            group = 'unknown'
        elif name.lower() in names or base_name(name) in names or first(name) in firsts:
            group = 'other'
        else:
            group = 'new'
        items.append({'uuid': s['uuid'], 'name': name, 'provider': s.get('provider') or '', 'mux': s.get('multiplex'),
                      'langs': langs[:4], 'lang': main, 'encrypted': enc, 'group': group,
                      'hd': (video[0].get('height') or 0) >= 700 or s['dvb_servicetype'] in (17, 25, 31, 32)})
        seen.add((name.lower(), enc))  # gleicher Name auf mehreren Transpondern: nur einmal
        if key:
            seen_keys.add(key)
    key = lambda x: (x['provider'].lower(), x['name'].lower())
    items.sort(key=key)
    if cache:  # Zwischenergebnis eines noch laufenden Suchlaufs nicht merken
        CACHE.clear()
        CACHE[stand] = items
    return items


def scan_keep(app, uuid, keep):
    """Sender, der nur zeitweise sendet: nicht mehr (oder wieder) als verschwunden melden. Merkt sich die uuid."""
    if not re.fullmatch(r'[0-9a-f]{32}', uuid or ''):
        raise ValueError(_('srv.bad_channel'))
    known = {c['uuid'] for c in grid(app.tvh, 'channel/grid')}
    kept = (set(app.cfg.get('scan_keep') or []) & known) - {uuid}
    app.change(scan_keep=sorted(kept | ({uuid} if keep else set())) or None)
    return {'ok': True}


def scan_result(tvh, keep=()):
    """Wertet den letzten Suchlauf aus: Kandidaten für neue Sender (siehe candidates) und Sender, von denen
    kein Dienst mehr ausgestrahlt wird (siehe alive, onair.py)."""
    t0 = scan_started()
    if not t0:
        raise ValueError(_('srv.no_scan'))
    fresh = t0 - SEEN_SLACK
    status = scan_status(tvh)
    if not status['running']:
        onair.start(tvh, t0, own=True)
        status['onair'] = onair.status(t0)
    chans = grid(tvh, 'channel/grid')
    svcs = {s['uuid']: s for s in grid(tvh, 'mpegts/service/grid')}
    items = [i for i in candidates(tvh, t0, chans, svcs, not status['running'])
             if not (svcs.get(i['uuid']) or {}).get('channel')]
    languages = {}
    for i in items:
        if i['lang']:
            languages[i['lang']] = languages.get(i['lang'], 0) + 1
    autorecs = grid(tvh, 'dvr/autorec/grid')
    dead = []
    for c in chans:
        ss = [svcs.get(u) for u in c.get('services', [])]
        seen = [s for s in ss if s and alive(s, fresh)]
        if any(not onair.gone(t0, s) for s in seen):
            continue
        dead.append({'uuid': c['uuid'], 'name': c.get('name') or '', 'number': c.get('number') or 0,
                     'enabled': c.get('enabled'), 'gone': bool(seen),  # nur der Name wird noch ausgestrahlt
                     'keep': c['uuid'] in keep,  # auf Wunsch nicht melden (scan_keep)
                     'last_seen': max([s.get('last_seen') or 0 for s in ss if s] or [0]),
                     'missing': any(s and s.get('auto') == MISSING for s in ss),
                     'noname': any(s and NONAME.match(s.get('svcname') or '') for s in ss),
                     'autorecs': [a.get('name') or a.get('title') for a in autorecs if a.get('channel') == c['uuid']]})
    return {'status': status, 'items': items, 'languages': languages,
            'dead': sorted(dead, key=lambda d: d['number']),
            'next_number': max([c.get('number') or 0 for c in chans] or [0]) + 1}


def scan_add(tvh, uuids):
    """Legt für die Dienste Sender an, fortlaufend nach der höchsten vorhandenen Nummer, und schaltet die
    Dienste ein, falls sie in TVHeadend abgeschaltet sind."""
    chans = grid(tvh, 'channel/grid')
    svcs = {s['uuid']: s for s in grid(tvh, 'mpegts/service/grid')}
    number = max([c.get('number') or 0 for c in chans] or [0])
    keys = stream_keys(tvh, svcs)
    taken = {keys[u] for u, s in svcs.items() if s.get('channel') and u in keys}
    added = []
    for u in uuids:
        s = svcs.get(u)
        if not s or s.get('channel') or (keys.get(u) and keys[u] in taken):
            continue  # unbekannt, inzwischen zugeordnet oder derselbe Dienst hat schon einen Sender
        if keys.get(u):
            taken.add(keys[u])
        number += 1
        res = tvh.call('channel/create', conf=json.dumps({'enabled': True, 'autoname': True,
                                                          'name': s.get('svcname') or '', 'number': number,
                                                          'services': [u]}))
        if res.get('uuid'):
            if not s.get('enabled'):  # abgeschaltete Dienste liefern kein Bild, der Sender bliebe stumm
                tvh.call('idnode/save', node=json.dumps({'uuid': u, 'enabled': 1}))
            added.append({'name': s.get('svcname'), 'number': number})
        else:
            number -= 1
    # Programmdaten: Transponder, deren EPG-Abfrage abgeschaltet ist (z. B. weil dort bisher kein
    # eigener Sender lag), für die neuen Sender wieder auf „automatisch“ stellen
    muxes = {svcs[u].get('multiplex_uuid') for u in uuids if u in svcs}
    for m in grid(tvh, 'mpegts/mux/grid'):
        if m['uuid'] in muxes and m.get('epg') == 0:
            tvh.call('idnode/save', node=json.dumps({'uuid': m['uuid'], 'epg': 1}))
    return {'added': added}


def scan_delete(tvh, uuids):
    """Löscht Sender einzeln (gemischte Listen löscht TVHeadend nur teilweise). Liegt danach auf einem Transponder
    kein Sender mehr, wird dort die EPG-Abfrage abgeschaltet: Fremde Transponder (z. B. Movistar+) senden auch
    Programmdaten für andere Sender – so hatte ein spanischer 24-Stunden-Platzhalter das Programm von arte ersetzt."""
    chans = grid(tvh, 'channel/grid')
    known = {c['uuid']: c.get('name') for c in chans}
    svc_mux = {s['uuid']: s.get('multiplex_uuid') for s in grid(tvh, 'mpegts/service/grid')}
    touched = {svc_mux.get(s) for c in chans if c['uuid'] in uuids for s in c.get('services', [])} - {None}
    deleted = []
    for u in uuids:
        if u in known:
            tvh.call('idnode/delete', uuid=u)
            deleted.append(known[u])
    epg_off = []
    for m in grid(tvh, 'mpegts/mux/grid'):
        if m['uuid'] in touched and not m.get('num_chn') and m.get('epg'):
            tvh.call('idnode/save', node=json.dumps({'uuid': m['uuid'], 'epg': 0}))
            epg_off.append(m.get('name'))
    return {'deleted': deleted, 'epg_off': epg_off}


def scan_duplicates(tvh):
    """Sender mit genau gleichem Namen (z. B. nach einem Suchlauf doppelt angelegt) – mit allem, woran man sie
    unterscheiden kann: Transponder, Anbieter, Auflösung, Verschlüsselung, zuletzt gesehen, Serienaufnahmen."""
    chans = grid(tvh, 'channel/grid')
    by_name = {}
    for c in chans:
        by_name.setdefault((c.get('name') or '').strip(), []).append(c)
    groups = {n: cs for n, cs in by_name.items() if n and len(cs) > 1}
    if not groups:
        return {'groups': []}
    svcs = {s['uuid']: s for s in grid(tvh, 'mpegts/service/grid')}
    autorecs = {}
    for a in grid(tvh, 'dvr/autorec/grid'):
        autorecs.setdefault(a.get('channel'), []).append(a.get('name') or a.get('title') or '')
    planned = {}
    for e in tvh.call('dvr/entry/grid_upcoming', limit=100000).get('entries', []):
        planned[e.get('channel')] = planned.get(e.get('channel'), 0) + 1
    out = []
    for name, cs in sorted(groups.items(), key=lambda g: g[0].lower()):
        items = []
        for c in sorted(cs, key=lambda c: c.get('number') or 1 << 30):
            ss = [svcs[u] for u in c.get('services', []) if u in svcs]
            items.append({'uuid': c['uuid'], 'name': name, 'number': c.get('number') or 0,
                          'enabled': c.get('enabled', True),
                          'services': [{'mux': s.get('multiplex') or '', 'provider': s.get('provider') or '',
                                        'svcname': s.get('svcname') or '', 'sid': s.get('sid'),
                                        'hd': s.get('dvb_servicetype') in (17, 25, 31, 32),
                                        'encrypted': bool(s.get('encrypted')), 'enabled': bool(s.get('enabled')),
                                        'missing': s.get('auto') == 2, 'last_seen': s.get('last_seen') or 0}
                                       for s in ss],
                          'autorecs': autorecs.get(c['uuid'], []), 'planned': planned.get(c['uuid'], 0)})
        out.append({'name': name, 'channels': items})
    return {'groups': out}


def mux_groups(tvh):
    """Transponder-Einträge nach Signal (ONID/TSID) gruppiert."""
    groups = {}
    for m in grid(tvh, 'mpegts/mux/grid'):
        if m.get('tsid') is not None:
            groups.setdefault((m.get('onid'), m.get('tsid')), []).append(m)
    return groups


def mux_desc(m):
    return {'uuid': m['uuid'], 'name': m.get('name') or '', 'symbolrate': m.get('symbolrate'),
            'delsys': m.get('delsys') or '', 'modulation': m.get('modulation') or '',
            'services': m.get('num_svc') or 0, 'channels': m.get('num_chn') or 0,
            'created': m.get('created') or 0, 'ok': m.get('scan_result') == 1}


def stale_muxes(tvh):
    """Veraltete Transponder-Einträge: Kopien desselben Signals (gleiche ONID/TSID), an denen kein Sender hängt
    und bei denen der Suchlauf fehlschlägt – meist alte Einträge mit überholter Frequenz, Symbolrate oder
    Modulation, während eine andere Kopie das Signal empfängt. Sie erzeugen nur „Ohne Empfang“-Meldungen.
    Haben alle Kopien eines Signals weder Empfang noch Dienste, gelten sie alle als veraltet.
    Schon deaktivierte Einträge zählen nicht mehr (siehe disable_muxes)."""
    desc = mux_desc
    out = []
    for (onid, tsid), ms in mux_groups(tvh).items():
        if len(ms) < 2:
            continue
        good = [m for m in ms if m.get('scan_result') == 1]
        dead = [m for m in ms if m.get('scan_result') != 1 and not m.get('num_chn') and m.get('enabled', 1) == 1]
        if not good and any(m.get('num_svc') for m in ms):
            continue  # kein Empfang, aber Dienste – vielleicht nur gerade gestört; nicht anfassen
        if dead:
            out.append({'onid': onid, 'tsid': tsid, 'stale': [desc(m) for m in dead], 'good': [desc(m) for m in good]})
    out.sort(key=lambda g: g['stale'][0]['name'])
    return {'groups': out}


def disable_muxes(tvh, uuids):
    """Deaktiviert Einträge, die stale_muxes noch als veraltet meldet (keine Sender). Nicht löschen: Ist im
    Netzwerk die automatische Erkennung an, legt TVHeadend einen gelöschten Eintrag neu an, sobald es die
    Senderliste des Netzes (NIT) wieder liest – dort steht das Signal oft noch mit den alten Werten. Einen
    deaktivierten Eintrag findet es dort wieder und lässt ihn in Ruhe; abgestimmt wird er nie mehr."""
    allowed = {m['uuid']: m['name'] for g in stale_muxes(tvh)['groups'] for m in g['stale']}
    done = []
    for u in uuids:
        if u in allowed:
            tvh.call('idnode/save', node=json.dumps({'uuid': u, 'enabled': 0}))
            done.append(allowed[u])
    return {'disabled': done}


# ---------- Deaktivierte Kopie wieder probieren ----------
# Ein deaktivierter „veralteter“ Eintrag kann wieder der richtige werden, wenn der Sender seine Ausstrahlung auf
# genau diese Werte umstellt (oft kündigt die NIT das schon vorher an). Dann hat der bisherige Eintrag keinen
# Empfang mehr. Ablauf: Kopie einschalten und suchen lassen (revive_try, revive_status); findet sie Dienste, die
# Sender von den Diensten des alten Eintrags auf die gleichen (gleiche SID) des neuen umhängen (revive_move),
# sonst die Kopie wieder abschalten (revive_undo).
def revivable_muxes(tvh):
    """Signale, deren Eintrag mit Sendern beim letzten Suchlauf keinen Empfang hatte und die eine deaktivierte
    Kopie mit anderen Empfangsdaten haben."""
    out = []
    for (onid, tsid), ms in mux_groups(tvh).items():
        broken = [m for m in ms if m.get('enabled', 1) == 1 and m.get('num_chn') and m.get('scan_result') == 2]
        spare = [m for m in ms if m.get('enabled', 1) == 0]
        if broken and spare and not any(m.get('scan_result') == 1 and m.get('enabled', 1) == 1 for m in ms):
            out.append({'onid': onid, 'tsid': tsid, 'broken': [mux_desc(m) for m in broken],
                        'spare': [mux_desc(m) for m in spare]})
    out.sort(key=lambda g: g['broken'][0]['name'])
    return {'groups': out}


def _same_signal(tvh, uuid):
    """Die Gruppe (alle Einträge desselben Signals), zu der ein Eintrag gehört – oder Fehler."""
    for ms in mux_groups(tvh).values():
        if any(m['uuid'] == uuid for m in ms):
            return ms
    raise ValueError(_('srv.mux_not_found'))


def revive_try(tvh, uuid):
    ms = _same_signal(tvh, uuid)
    m = next(m for m in ms if m['uuid'] == uuid)
    if m.get('enabled', 1) == 1 or m.get('num_chn'):
        raise ValueError(_('srv.mux_not_spare'))
    tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'enabled': 1}))
    tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'scan_state': 1}))
    return revive_status(tvh, uuid)


def revive_status(tvh, uuid):
    m = next(m for m in _same_signal(tvh, uuid) if m['uuid'] == uuid)
    busy = m.get('scan_state') in (1, 2, 3)
    return {'busy': busy, 'ok': not busy and m.get('scan_result') == 1 and bool(m.get('num_svc')),
            'failed': not busy and m.get('scan_result') == 2, 'services': m.get('num_svc') or 0,
            'name': m.get('name') or ''}


def revive_undo(tvh, uuid):
    """Kopie wieder abschalten – nur, solange keine Sender an ihr hängen."""
    m = next(m for m in _same_signal(tvh, uuid) if m['uuid'] == uuid)
    if m.get('num_chn'):
        raise ValueError(_('srv.mux_has_channels'))
    if m.get('scan_state') in (1, 2, 3):
        tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'scan_state': 0}))
    tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'enabled': 0}))
    return {'ok': True}


def revive_move(tvh, uuid):
    """Sender von den Diensten der übrigen Einträge desselben Signals auf die Dienste dieser Kopie umhängen
    (zugeordnet über die SID), die neuen Dienste einschalten und die alten Einträge ohne Sender abschalten."""
    ms = _same_signal(tvh, uuid)
    old = {m['uuid'] for m in ms if m['uuid'] != uuid}
    svcs = grid(tvh, 'mpegts/service/grid')
    new_by_sid = {s.get('sid'): s for s in svcs if s.get('multiplex_uuid') == uuid}
    old_to_new = {s['uuid']: new_by_sid[s.get('sid')] for s in svcs
                  if s.get('multiplex_uuid') in old and s.get('sid') in new_by_sid}
    old_svcs = {s['uuid'] for s in svcs if s.get('multiplex_uuid') in old}
    moved, missing = [], []
    for c in grid(tvh, 'channel/grid'):
        cs = c.get('services') or []
        if not any(u in old_svcs for u in cs):
            continue
        new = []
        for u in cs:
            n = old_to_new.get(u)
            new.append(n['uuid'] if n else u)
            if n and not n.get('enabled'):
                tvh.call('idnode/save', node=json.dumps({'uuid': n['uuid'], 'enabled': 1}))
        if new != cs:
            tvh.call('idnode/save', node=json.dumps({'uuid': c['uuid'], 'services': list(dict.fromkeys(new))}))
            moved.append(c.get('name') or '')
        if any(u in old_svcs for u in new):  # Dienst gibt es auf der Kopie nicht
            missing.append(c.get('name') or '')
    if not missing:
        for u in old:
            tvh.call('idnode/save', node=json.dumps({'uuid': u, 'enabled': 0}))
    return {'moved': moved, 'missing': missing}

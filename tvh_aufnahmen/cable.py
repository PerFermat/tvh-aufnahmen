"""Frequenz-Suchlauf für Kabelnetze (DVB-C).

Im Kabel findet TVHeadend oft nicht alle Transponder: Die Startliste des Anbieters ist veraltet, und viele
Netze kündigen nicht alle Transponder in ihrer Netzinformation (NIT) an – dann musste man sie von Hand
anlegen. Hier probiert das Programm das Kanalraster selbst durch: Für jede Frequenz (und gewählte Symbolraten
und Modulationen) legt es vorübergehend einen Transponder an und lässt ihn von TVHeadend prüfen. Wo der Tuner
einrastet und Dienste findet, bleibt er; alle übrigen Versuche werden danach wieder gelöscht, ebenso Treffer,
die dasselbe Signal (ONID/TSID) wie ein schon vorhandener Transponder liefern. Frequenzen, auf denen es schon
einen Transponder gibt, werden übersprungen. Der Ablauf steht in STATE und übersteht einen Neustart."""
import json
import os
import time

from .i18n import _
from .scan import STAMP, grid

STATE = os.path.expanduser('~/.cache/tvh-aufnahmen/kabelsuche.json')
CLASS = 'dvb_network_dvbc'
MODULATIONS = ('QAM/AUTO', 'QAM/256', 'QAM/128', 'QAM/64')
NEAR = 2_000_000  # Hz: so nah an einem vorhandenen Transponder gilt die Frequenz als schon belegt


def networks(tvh):
    """Kabelnetze in TVHeadend (leer, wenn es keine gibt – dann zeigt die Oberfläche den Abschnitt nicht).
    raster: Start des 8-MHz-Rasters, das die vorhandenen Transponder nutzen, auf kHz genau (z. B. 114, 113 oder
    114,25 MHz) – so treffen die Versuche die Kanalmitten des Anbieters; top: Obergrenze, mindestens 858 MHz,
    höher, wenn das Netz schon höhere Frequenzen nutzt (DOCSIS 3.1 bis etwa 1 GHz); dazu die häufigste
    Symbolrate und Modulation."""
    out, muxes = [], grid(tvh, 'mpegts/mux/grid')
    for n in grid(tvh, 'mpegts/network/grid'):
        entry = (tvh.call('idnode/load', uuid=n['uuid']).get('entries') or [{}])[0]
        if entry.get('class') != CLASS:
            continue
        mine = [m for m in muxes if m.get('network_uuid') == n['uuid'] and m.get('frequency')]
        common = lambda vals: max(set(vals), key=vals.count) if vals else None
        off = common([round(m['frequency'] / 1000) % 8000 for m in mine])  # kHz im 8-MHz-Raster
        sr = common([round((m.get('symbolrate') or 0) / 1000) for m in mine if m.get('symbolrate')])
        mod = common([m.get('constellation') for m in mine if m.get('constellation') in MODULATIONS])
        out.append({'uuid': n['uuid'], 'name': n.get('networkname') or '', 'muxes': len(mine),
                    'raster': (110000 + (off - 110000) % 8000) / 1000 if off is not None else 114,
                    'top': max([858] + [round(m['frequency'] / 1e6, 3) for m in mine]), 'symbolrate': sr or 6900,
                    'modulation': mod or 'QAM/256'})
    return out


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, 'w') as f:
        json.dump(st, f)


def frequencies(f_from, f_to, step):
    """Kanalmitten in Hz (Eingabe in MHz)."""
    f, out = float(f_from), []
    while f <= float(f_to) + 0.001 and len(out) < 400:
        out.append(int(round(f * 1_000_000)))
        f += float(step)
    return out


def start(tvh, req):
    st = load_state()
    if st and not st.get('finished'):
        raise ValueError(_('cab.running'))
    nets = {n['uuid']: n for n in networks(tvh)}
    net = req.get('network')
    if net not in nets:
        raise ValueError(_('cab.no_network'))
    try:
        if not 40 <= float(req.get('from', 114)) <= float(req.get('to', 858)) <= 1006:
            raise ValueError
        freqs = frequencies(req.get('from', 114), req.get('to', 858), req.get('step', 8))
        rates = sorted({int(float(r)) for r in req.get('symbolrates') or [] if 1000 <= float(r) <= 7500})
    except (TypeError, ValueError):
        raise ValueError(_('cab.bad_input'))
    mods = [m for m in req.get('modulations') or [] if m in MODULATIONS]
    if not freqs or not rates or not mods or float(req.get('step', 8)) < 1:
        raise ValueError(_('cab.bad_input'))
    existing = [m.get('frequency') or 0 for m in grid(tvh, 'mpegts/mux/grid') if m.get('network_uuid') == net]
    tries, skipped = [], 0
    for f in freqs:
        if any(abs(f - e) <= NEAR for e in existing):
            skipped += 1
            continue
        for sr in rates:
            for mod in mods:
                tries.append((f, sr, mod))
    if len(tries) > 1500:
        raise ValueError(_('cab.too_many', n=len(tries)))
    created = []
    for f, sr, mod in tries:
        res = tvh.call('mpegts/network/mux_create', uuid=net, conf=json.dumps(
            {'enabled': 1, 'frequency': f, 'symbolrate': sr * 1000, 'constellation': mod, 'fec': 'AUTO'}))
        if res.get('uuid'):
            created.append({'uuid': res['uuid'], 'frequency': f, 'symbolrate': sr, 'modulation': mod})
    for c in created:  # gleich prüfen lassen, auch wenn das Netz „ersten Suchlauf überspringen“ eingestellt hat
        tvh.call('idnode/save', node=json.dumps({'uuid': c['uuid'], 'scan_state': 1}))
    if not os.path.exists(STAMP):  # „Ergebnis auswerten“ braucht einen Suchlauf-Zeitpunkt; einen vorhandenen nicht ändern
        with open(STAMP, 'w') as f:
            f.write(str(int(time.time())))
    save_state({'network': net, 'started': int(time.time()), 'created': created, 'skipped': skipped,
                'finished': False, 'found': []})
    return status(tvh)


def status(tvh):
    """Fortschritt; sind alle Versuche geprüft, wird aufgeräumt (finish)."""
    st = load_state()
    if not st:
        return {'networks': networks(tvh), 'job': None}
    if not st.get('finished'):
        muxes = {m['uuid']: m for m in grid(tvh, 'mpegts/mux/grid')}
        mine = [muxes[c['uuid']] for c in st['created'] if c['uuid'] in muxes]
        pending = sum(1 for m in mine if m.get('scan_state') in (1, 2, 3))
        st['checked'] = len(mine) - pending
        st['locked'] = sum(1 for m in mine if m.get('scan_result') in (1, 3) and m.get('num_svc'))
        if not pending:
            finish(tvh, st, muxes)
        save_state(st)
    job = {k: st.get(k) for k in ('started', 'skipped', 'finished', 'found', 'checked', 'locked', 'cancelled',
                                  'removed')}
    job['total'] = len(st['created'])
    return {'networks': networks(tvh), 'job': job}


def finish(tvh, st, muxes):
    """Behalten, was Dienste liefert und kein schon vorhandenes Signal doppelt; den Rest löschen."""
    mine = {c['uuid'] for c in st['created']}
    known = {(m.get('onid'), m.get('tsid')) for u, m in muxes.items()
             if u not in mine and m.get('network_uuid') == st['network'] and m.get('tsid') is not None}
    found, removed = [], 0
    for c in st['created']:
        m = muxes.get(c['uuid'])
        if not m:
            continue
        key = (m.get('onid'), m.get('tsid'))
        if m.get('scan_result') in (1, 3) and m.get('num_svc') and m.get('tsid') is not None and key not in known:
            known.add(key)
            found.append(dict(c, services=m.get('num_svc'), tsid=m.get('tsid'), name=m.get('name') or ''))
        else:
            tvh.call('idnode/delete', uuid=c['uuid'])
            removed += 1
    st.update(finished=int(time.time()), found=found, removed=removed)


def cancel(tvh):
    """Abbrechen: wartende Prüfungen stoppen, dann wie am Ende aufräumen (Gefundenes bleibt)."""
    st = load_state()
    if not st or st.get('finished'):
        return status(tvh)
    muxes = {m['uuid']: m for m in grid(tvh, 'mpegts/mux/grid')}
    for c in st['created']:
        m = muxes.get(c['uuid'])
        if m and m.get('scan_state') in (1, 2, 3):
            tvh.call('idnode/save', node=json.dumps({'uuid': c['uuid'], 'scan_state': 0}))
    finish(tvh, st, {m['uuid']: m for m in grid(tvh, 'mpegts/mux/grid')})
    st['cancelled'] = True
    save_state(st)
    return status(tvh)


def clear():
    """Ergebnis eines beendeten Laufs vergessen (die gefundenen Transponder bleiben in TVHeadend)."""
    st = load_state()
    if st and st.get('finished'):
        os.remove(STATE)
    return {'job': None}

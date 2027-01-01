"""Senden die Sender noch? Nach dem Sendersuchlauf (scan.py) liest das Tool auf jedem Transponder mit Fernsehsendern
selbst die Programmliste (PAT). TVHeadend genügt der Name im Senderverzeichnis (SDT), um einen Dienst als „gesehen“ zu
führen – manche abgeschalteten Sender stehen dort aber weiter, sogar als laufend. In der PAT fehlen sie.

Gelesen wird mit kleiner Gewichtung: Aufnahmen und Fernsehen verdrängen die Prüfung, nie umgekehrt. Was sich nicht
lesen ließ (kein Tuner frei, kein Empfang), gilt als nicht geprüft."""
import json
import os
import threading
import time

FILE = os.path.expanduser('~/.cache/tvh-aufnahmen/scan-pat.json')
WAIT = 6     # Sekunden je Transponder
WEIGHT = 10  # über dem EPG-Abruf von TVHeadend (4), der sonst den freien Tuner behält; Fernsehen hat 100, Aufnahmen mehr
AGAIN = 30   # frühestens so viele Sekunden nach der letzten Prüfung noch einmal
RECENT = 2 * 86400  # von selbst nur nach einem so frischen Suchlauf
STATE = {'t0': 0, 'at': 0, 'running': False, 'done': 0, 'total': 0, 'muxes': {}, 'skipped': {}}
LOCK = threading.Lock()


class Pat:
    """Setzt aus TS-Paketen die Programmliste zusammen; sids ist erst gesetzt, wenn alle Teile da sind."""
    def __init__(self, tsid):
        self.tsid, self.rest, self.buf, self.parts, self.sids = tsid, b'', None, {}, None

    def feed(self, data):
        data = self.rest + data
        i = 0
        while i + 188 <= len(data):
            if data[i] != 0x47:
                i += 1
                continue
            self.packet(data[i:i + 188])
            i += 188
        self.rest = data[i:]
        return self.sids

    def packet(self, p):
        if (p[1] & 0x1f) << 8 | p[2] or p[1] & 0x80 or not p[3] & 0x10:  # nur PID 0, fehlerfrei, mit Inhalt
            return
        body = p[4 + (p[4] + 1 if p[3] & 0x20 else 0):]
        if p[1] & 0x40:
            if not body or 1 + body[0] > len(body):
                return
            self.buf = body[1 + body[0]:]
        elif self.buf is not None:
            self.buf += body
        b = self.buf
        if b and len(b) >= 8:
            end = 3 + ((b[1] & 0x0f) << 8 | b[2])
            if len(b) >= end:
                self.section(b[:end])
                self.buf = None

    def section(self, b):
        # Tabelle 0, gültig (nicht erst angekündigt) und vom richtigen Transponder – direkt nach dem Umschalten könnten
        # noch Reste des vorigen kommen
        if b[0] or len(b) < 12 or not b[5] & 1 or (b[3] << 8 | b[4]) != self.tsid:
            return
        version = b[5] >> 1 & 0x1f
        if any(v != version for v, _s in self.parts.values()):
            self.parts = {}
        self.parts[b[6]] = (version, {b[i] << 8 | b[i + 1] for i in range(8, len(b) - 7, 4)} - {0})
        if len(self.parts) > b[7]:
            self.sids = set().union(*(s for _v, s in self.parts.values()))


def read_pat(tvh, mux):
    """Nummern (SID) der Programme, die der Transponder gerade ausstrahlt – None, wenn er sich nicht lesen ließ."""
    pat, end = Pat(mux.get('tsid')), time.time() + WAIT
    try:
        with tvh.opener.open('%s/stream/mux/%s?pids=0&weight=%d' % (tvh.url, mux['uuid'], WEIGHT), timeout=WAIT) as r:
            while time.time() < end:
                data = r.read1(65536)
                if not data:
                    break
                if pat.feed(data) is not None:
                    return pat.sids
    except (OSError, ValueError):  # kein Tuner frei, keine Daten, TVHeadend antwortet nicht
        pass
    return None


def load():
    with LOCK:
        if not STATE['t0'] and not STATE['running']:
            try:
                with open(FILE) as f:
                    STATE.update({k: v for k, v in json.load(f).items() if k in STATE}, running=False)
            except (OSError, ValueError):
                pass
    return STATE


def start(tvh, t0, own=False):
    """Die Prüfung zum Suchlauf t0 beginnen, falls sie fehlt; own: der Nutzer wertet gerade aus – dann auch bei einem
    älteren Suchlauf, und was zuletzt nicht ging, wird noch einmal versucht."""
    st, now = load(), time.time()
    with LOCK:
        fresh = st['t0'] != t0
        if st['running'] or not t0 or not (own or fresh and now - t0 < RECENT):
            return
        if not fresh and (not st['skipped'] or now - st['at'] < AGAIN):
            return
        if fresh:
            st.update(muxes={}, skipped={})
        st.update(t0=t0, running=True, done=0, total=0)
    threading.Thread(target=work, args=(tvh, set(st['skipped'])), daemon=True).start()


def work(tvh, only):
    try:
        grid = lambda path: tvh.call(path, limit=100000, all=1).get('entries', [])  # noqa: E731
        from .scan import maybe_new  # scan.py benutzt dieses Modul
        used = {u for c in grid('channel/grid') for u in c.get('services') or []}
        svcs = grid('mpegts/service/grid')
        own = {s.get('multiplex_uuid') for s in svcs if s['uuid'] in used and s.get('enabled')}
        # auch wo es (noch) keinen eigenen Sender gibt – sonst gälten abgeschaltete, schon gelöschte wieder als neu
        wanted = own | {s.get('multiplex_uuid') for s in svcs if maybe_new(s, STATE['t0'])}
        muxes = [m for m in grid('mpegts/mux/grid') if m['uuid'] in wanted and m.get('scan_result') == 1
                 and m.get('enabled', 1) == 1 and m.get('tsid') is not None and (not only or m['uuid'] in only)]
        muxes.sort(key=lambda m: m['uuid'] not in own)
        STATE.update(total=len(muxes), skipped={})
        for m in muxes:
            sids = read_pat(tvh, m)
            with LOCK:
                if sids is None:
                    STATE['skipped'][m['uuid']] = m.get('name') or ''
                else:
                    STATE['muxes'][m['uuid']] = sorted(sids)
                STATE['done'] += 1
        for m in [m for m in muxes if m['uuid'] in STATE['skipped']]:  # zweiter Anlauf: oft war der Tuner nur gerade belegt
            sids = read_pat(tvh, m)
            if sids is not None:
                with LOCK:
                    STATE['muxes'][m['uuid']] = sorted(sids)
                    del STATE['skipped'][m['uuid']]
    except (OSError, ValueError) as e:
        print('Suchlauf, Programmlisten: %s' % e, flush=True)
    finally:
        with LOCK:
            STATE.update(running=False, at=int(time.time()))
            os.makedirs(os.path.dirname(FILE), exist_ok=True)
            with open(FILE + '.tmp', 'w') as f:
                json.dump(STATE, f)
            os.replace(FILE + '.tmp', FILE)


def status(t0):
    st = load()
    with LOCK:
        if st['t0'] != t0:
            return {'running': False, 'done': 0, 'total': 0, 'skipped': []}
        return {'running': st['running'], 'done': st['done'], 'total': st['total'],
                'skipped': sorted(st['skipped'].values())}


def gone(t0, s):
    """Fehlt der Dienst in der gelesenen Programmliste seines Transponders?"""
    st = load()
    with LOCK:
        sids = st['muxes'].get(s.get('multiplex_uuid')) if st['t0'] == t0 else None
    return sids is not None and s.get('sid') not in sids

"""HTSP, das Protokoll von TVHeadend für Kodi – nur so viel, wie nötig ist, damit TVHeadend für einen Sender den
Timeshift-Puffer anlegt (shift.py). Bild und Ton werden nicht übertragen: Alle Spuren sind abbestellt, gelesen wird
später direkt aus den Pufferdateien."""
import hashlib
import socket
import threading

VERSION = 34
MAP, S64, STR, BIN, LIST = 1, 2, 3, 4, 5
MAX_MESSAGE = 64 * 1024 * 1024


def encode(items):
    out = b''
    for k, v in items:
        if isinstance(v, dict):
            kind, b = MAP, encode(v.items())
        elif isinstance(v, (list, tuple)):
            kind, b = LIST, encode(('', x) for x in v)
        elif isinstance(v, bytes):
            kind, b = BIN, v
        elif isinstance(v, str):
            kind, b = STR, v.encode()
        else:
            kind, b = S64, int(v).to_bytes(8, 'little').rstrip(b'\0')
        name = k.encode()
        out += bytes([kind, len(name)]) + len(b).to_bytes(4, 'big') + name + b
    return out


def decode(b, as_list=False):
    out, p = [] if as_list else {}, 0
    while p + 6 <= len(b):
        kind, n, size = b[p], b[p + 1], int.from_bytes(b[p + 2:p + 6], 'big')
        name, v = b[p + 6:p + 6 + n].decode('utf-8', 'replace'), b[p + 6 + n:p + 6 + n + size]
        p += 6 + n + size
        if kind in (MAP, LIST):
            v = decode(v, kind == LIST)
        elif kind == STR:
            v = v.decode('utf-8', 'replace')
        elif kind == S64:
            v = int.from_bytes(v, 'little')
        if as_list:
            out.append(v)
        else:
            out[name] = v
    return out


def channel_id(uuid):
    """Nummer eines Senders in HTSP: die ersten vier Bytes seiner Kennung."""
    return int.from_bytes(bytes.fromhex(uuid)[:4], 'little') & 0x7fffffff


class Subscription:
    """Ein Sender mit Timeshift, bis close() – oder bis TVHeadend die Verbindung beendet (alive)."""
    def __init__(self, host, port, user, password, name, period, weight, started, on_demand=False):
        self.alive, self.started, self.on_demand = True, started, on_demand
        self.period, self.weight = period, weight
        self.sock = socket.create_connection((host, port), 5)
        try:
            self.f = self.sock.makefile('rb')
            hello = self.ask(method='hello', htspversion=VERSION, clientname=name, clientversion='1')
            if user:
                digest = hashlib.sha1((password or '').encode() + hello.get('challenge', b'')).digest()
                if self.ask(method='authenticate', username=user, digest=digest).get('noaccess'):
                    raise ValueError('HTSP: noaccess')
        except (OSError, ValueError):
            self.close()
            raise

    def send(self, **msg):
        b = encode(msg.items())
        self.sock.sendall(len(b).to_bytes(4, 'big') + b)

    def read(self):
        n = int.from_bytes(self.exactly(4), 'big')
        if n > MAX_MESSAGE:
            raise OSError('HTSP: %d' % n)
        return decode(self.exactly(n))

    def exactly(self, n):
        b = self.f.read(n)
        if len(b) < n:
            raise OSError('HTSP: closed')
        return b

    def ask(self, **msg):
        """Anfrage und ihre Antwort; Meldungen dazwischen (method) übergehen."""
        self.send(**msg)
        while True:
            r = self.read()
            if 'method' not in r:
                if r.get('error'):
                    raise ValueError('HTSP: %s' % r['error'])
                return r

    def subscribe(self, uuid, channel_name):
        cid = channel_id(uuid)
        if self.ask(method='getChannel', channelId=cid).get('channelName') != channel_name:
            raise ValueError('HTSP: channel')
        self.send(method='subscribe', channelId=cid, subscriptionId=1, weight=self.weight, normts=1,
                  timeshiftPeriod=self.period)
        self.sock.settimeout(None)
        threading.Thread(target=self.pump, daemon=True).start()

    def pump(self):
        try:
            while self.alive:
                m = self.read()
                if m.get('method') == 'subscriptionStart':
                    self.send(method='subscriptionFilterStream', subscriptionId=1,
                              disable=[s['index'] for s in m.get('streams') or [] if 'index' in s])
                    if self.on_demand:  # Puffer nur auf Verlangen: kurz anhalten, dann beginnt er
                        self.send(method='subscriptionSpeed', subscriptionId=1, speed=0)
                    self.started()
                elif m.get('method') == 'subscriptionStop' or m.get('error'):
                    break
        except (OSError, ValueError):
            pass
        self.close()

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

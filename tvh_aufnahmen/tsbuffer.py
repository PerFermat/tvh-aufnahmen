"""Timeshift-Puffer von TVHeadend lesen und als MPEG-TS schreiben.

TVHeadend 4.3 legt je Minute eine Datei an (timeshift_writer.c): Sätze aus Länge, Art, Zeit und Inhalt; bei Paketen
der Aufbau th_pkt_t (64-Bit-System), dahinter Kopfdaten (SPS/PPS …) und Nutzdaten je mit Länge. Die Bilder und
Tonpakete darin sind Byte für Byte die der Aufnahme desselben Senders, nur mit einem festen Zeitversatz. Deshalb lässt
sich ein Stück Puffer nahtlos vor eine Aufnahme setzen, ohne diese zu verändern (join)."""
import hashlib
import os
import re
import struct

HEAD = struct.Struct('<Qiq')          # Länge (ab Art), Art, Zeit in µs seit Beginn des Puffers
PKT = struct.Struct('<qqqiiBBBBB')    # dts, pts, pcr, Dauer, (Zähler), Spurart, Fehler, Spur, Werbung, Bildart
PKT_LEN = 64
SMT_PACKET, SMT_MAX = 0, 20
MAX_PACKET = 32 * 1024 * 1024
CHUNK = 1024 * 1024
WRAP = 1 << 33
HZ = 90000
TS = 188
READ = 24 * 1024 * 1024 // TS * TS    # so viel vom Anfang der Aufnahme wird zum Wiederfinden gelesen
VIDEO = {7: 0x02, 9: 0x1b, 20: 0x24}  # Spurart in TVHeadend (streaming_component_type_t) → Art in der PMT
AUDIO = {8: 0x04, 10: 0x81, 13: 0x0f, 16: 0x87, 17: 0x0f}
MPEG2, HEVC, DVBSUB = 7, 20, 12
START = re.compile(b'\x00\x00\x01')
PRIVATE = (10, 16, DVBSUB)            # als „private stream 1“ (0xbd)


class Unreadable(ValueError):
    """Der Puffer hat einen anderen Aufbau als erwartet."""


class Stopped(Exception):
    """Unterbrochen (pace) – später von vorn."""


def read_paced(f, pace, size=-1):
    """Wie f.read(size), in Stücken: pace(n) wird für je n gelesene oder geschriebene Bytes gerufen; es kann bremsen
    oder mit Stopped abbrechen."""
    if not pace:
        return f.read(size)
    parts, left = [], size
    while left:
        b = f.read(CHUNK if left < 0 else min(CHUNK, left))
        if not b:
            break
        parts.append(b)
        left -= len(b) if left > 0 else 0
        pace(len(b))
    return b''.join(parts)


class Packet:
    __slots__ = ('kind', 'track', 'dts', 'pts', 'pcr', 'key', 'time', 'meta', 'data')

    def __init__(self, kind, track, dts, pts, pcr, key, time, meta, data):
        self.kind, self.track, self.dts, self.pts, self.pcr = kind, track, dts, pts, pcr
        self.key, self.time, self.meta, self.data = key, time, meta, data

    @property
    def video(self):
        return self.kind in VIDEO

    def payload(self):
        """Inhalt wie in der Sendung: DVB-Untertitel mit der Hülle, die TVHeadend entfernt; bei H.264/HEVC steht die
        Bildgrenze (AUD) wieder vor den Kopfdaten (SPS/PPS)."""
        if self.kind == DVBSUB:
            return b'\x20\x00' + self.data + b'\xff'
        if not self.video:
            return self.data
        data = self.data
        if self.key and self.meta and self.meta[:64].lstrip(b'\0') not in data[:len(self.meta) + 64]:
            data = self.meta + data
        if self.kind == MPEG2:
            return data
        if self.key:
            for m in START.finditer(data[:4096]):
                if nal(self.kind, data, m.end()) != 'aud':
                    continue
                nxt = START.search(data, m.end())
                if m.start() and nxt:
                    a, b = m.start(), nxt.start()
                    data = data[a:b].rstrip(b'\0') + b'\0' + data[:a].rstrip(b'\0') + b'\0' + data[b:]
                break
        return b'\0\0\0' + data.lstrip(b'\0')


def packets(path, pace=None):
    """Die Bild-, Ton- und Untertitelpakete einer Minutendatei. Ein angefangener Satz am Ende (die Datei wird gerade
    geschrieben) beendet das Lesen; passt der Aufbau nicht, Unreadable."""
    with open(path, 'rb') as f:
        b = read_paced(f, pace)
    for p, _end in parse(b):
        if p:
            yield p


def parse(b):
    """(Paket oder None, Ende des Satzes) für alle vollständigen Sätze in b."""
    p, n = 0, len(b)
    while p + 8 <= n:
        size = int.from_bytes(b[p:p + 8], 'little')
        if size == 0:  # Dateiende
            p += 8
            yield None, p
            continue
        if p + HEAD.size > n:
            return
        _size, kind, time = HEAD.unpack_from(b, p)
        if not 12 <= size < MAX_PACKET or not 0 <= kind <= SMT_MAX:
            raise Unreadable('Satz %d/%d' % (size, kind))
        q = p + 8 + size
        if kind == SMT_PACKET:
            if size != 12 + PKT_LEN:
                raise Unreadable('Paket %d' % size)
            if q + 8 > n:
                return
            dts, pts, pcr, _dur, _ref, comp, _err, track, _com, frame = PKT.unpack_from(b, p + HEAD.size)
            parts = []
            for _i in range(2):
                if q + 8 > n:
                    return
                length = int.from_bytes(b[q:q + 8], 'little')
                if length > MAX_PACKET:
                    raise Unreadable('Länge %d' % length)
                parts.append(b[q + 8:q + 8 + length])
                q += 8 + length
            if q > n:
                return
            got = None
            if (comp in VIDEO or comp in AUDIO or comp == DVBSUB) and parts[1]:
                got = Packet(comp, track, dts, pts, pcr, comp in VIDEO and frame == 1, time, parts[0], parts[1])
            yield got, q
        elif q > n:
            return
        else:
            yield None, q
        p = q


def nal(kind, data, pos):
    """Art der NAL-Einheit an der Stelle pos: 'aud', 'slice' oder None."""
    if pos >= len(data):
        return None
    if kind == HEVC:
        n = data[pos] >> 1 & 63
        return 'aud' if n == 35 else 'slice' if n < 32 else None
    n = data[pos] & 31
    return 'aud' if n == 9 else 'slice' if n in (1, 5) else None


def picture(kind, data):
    """Kennung der Bilddaten: bei H.264/HEVC nur der erste Bildabschnitt – die Kopfdaten davor sortiert TVHeadend um."""
    if kind == MPEG2:
        return digest(data[data.find(b'\0\0\1\0'):])  # ab dem Bild selbst
    for m in START.finditer(data):
        if nal(kind, data, m.end()) == 'slice':
            nxt = START.search(data, m.end())
            return digest(data[m.end():nxt.start() if nxt else len(data)].rstrip(b'\0'))
    return None


def diff(a, b):
    """a − b bei Zeitstempeln mit 33 Bit."""
    return (a - b + WRAP // 2) % WRAP - WRAP // 2


# ---------- Aufnahme lesen ----------
class Pes:
    __slots__ = ('pid', 'sid', 'pts', 'dts', 'data')


def pes_units(buf):
    """Vollständige PES-Pakete eines TS-Stücks, in der Reihenfolge ihres Beginns je PID."""
    cur = {}
    for o in range(0, len(buf) - TS + 1, TS):
        if buf[o] != 0x47:
            raise Unreadable('kein MPEG-TS')
        pid, flags = (buf[o + 1] & 31) << 8 | buf[o + 2], buf[o + 3]
        if not flags & 0x10:
            continue
        q = o + 4 + (1 + buf[o + 4] if flags & 0x20 else 0)
        if buf[o + 1] & 0x40:
            if pid in cur:
                yield finish(pid, cur.pop(pid))
            if buf[q:q + 3] == b'\0\0\1' and buf[q + 3] in range(0xbd, 0xf0) and buf[q + 3] not in (0xbe, 0xbf):
                cur[pid] = bytearray()
        if pid in cur:
            cur[pid] += buf[q:o + TS]


def finish(pid, raw):
    def stamp(o):
        return ((raw[o] >> 1 & 7) << 30 | raw[o + 1] << 22 | raw[o + 2] >> 1 << 15 | raw[o + 3] << 7 | raw[o + 4] >> 1)
    p = Pes()
    p.pid, p.sid = pid, raw[3]
    p.pts = stamp(9) if raw[7] & 0x80 else None
    p.dts = stamp(14) if raw[7] & 0x40 else p.pts
    length = raw[4] << 8 | raw[5]
    p.data = bytes(raw[9 + raw[8]:6 + length if length else len(raw)])
    return p


def tables(buf):
    """Je eine vollständige PAT und PMT als TS-Pakete, die PID der PCR und die der Bild- und Untertitelspuren:
    (Pakete, PCR-PID, {PID: Spurart})."""
    pmt_pid, pcr, found, kinds = None, None, {}, {}
    part = {}
    for o in range(0, len(buf) - TS + 1, TS):
        pid = (buf[o + 1] & 31) << 8 | buf[o + 2]
        if pid not in (0, pmt_pid) or pid in found:
            continue
        start = bool(buf[o + 1] & 0x40)
        if start:
            part[pid] = []
        if pid not in part:
            continue
        part[pid].append(bytes(buf[o:o + TS]))
        raw = b''
        for i, x in enumerate(part[pid]):
            q = 4 + (1 + x[4] if x[3] & 0x20 else 0)
            raw += x[q + 1 + x[q]:] if i == 0 else x[q:]
        if len(raw) < 12 or len(raw) < 3 + ((raw[1] & 15) << 8 | raw[2]):
            continue
        found[pid] = part[pid]
        if pid == 0:
            for q in range(8, (raw[1] & 15) << 8 | raw[2], 4):
                if raw[q] << 8 | raw[q + 1]:
                    pmt_pid = (raw[q + 2] & 31) << 8 | raw[q + 3]
                    break
        else:
            pcr, q = (raw[8] & 31) << 8 | raw[9], 12 + ((raw[10] & 15) << 8 | raw[11])
            end = 3 + ((raw[1] & 15) << 8 | raw[2]) - 4
            while q + 5 <= end:
                n = (raw[q + 3] & 15) << 8 | raw[q + 4]
                kind = next((k for k, v in VIDEO.items() if v == raw[q]), None)
                d = q + 5
                while raw[q] == 6 and d + 2 <= q + 5 + n:
                    if raw[d] == 0x59:
                        kind = DVBSUB
                    d += 2 + raw[d + 1]
                if kind:
                    kinds[(raw[q + 1] & 31) << 8 | raw[q + 2]] = kind
                q += 5 + n
        if len(found) == 2:
            return found[0] + found[pmt_pid], pcr, kinds
    raise Unreadable('keine PMT')


# ---------- MPEG-TS schreiben ----------
def crc32(data):
    r = 0xffffffff
    for x in data:
        r ^= x << 24
        for _i in range(8):
            r = (r << 1 ^ 0x04c11db7 if r & 0x80000000 else r << 1) & 0xffffffff
    return r.to_bytes(4, 'big')


def section(pid, body):
    body += crc32(body)
    return bytes([0x47, 0x40 | pid >> 8, pid & 255, 0x10, 0]) + body + b'\xff' * (TS - 5 - len(body))


def make_tables(tracks, pcr):
    """PAT und PMT für einen Film ohne Vorlage. tracks: [{kind, pid, lang}]"""
    es = b''
    for t in tracks:
        info = b''
        if t['kind'] == DVBSUB:
            info = bytes([0x59, 8]) + (t.get('lang') or 'und').encode('latin-1')[:3].ljust(3) + b'\x10\0\1\0\1'
        elif t['kind'] in AUDIO and t.get('lang'):
            info = bytes([0x0a, 4]) + t['lang'].encode('latin-1', 'replace')[:3].ljust(3) + b'\0'
        kind = {**VIDEO, **AUDIO, DVBSUB: 6}[t['kind']]
        es += bytes([kind, 0xe0 | t['pid'] >> 8, t['pid'] & 255, 0xf0, len(info)]) + info
    n = len(es) + 13
    return [section(0, bytes([0, 0xb0, 13, 0, 1, 0xc1, 0, 0, 0, 1, 0xf0, 0])),
            section(0x1000, bytes([2, 0xb0 | n >> 8, n & 255, 0, 1, 0xc1, 0, 0, 0xe0 | pcr >> 8, pcr & 255, 0xf0, 0])
                    + es)]


class Writer:
    """Schreibt Pakete als TS. pids: Spur im Puffer → (PID, Stream-Id); offset: kommt zu allen Zeiten dazu."""
    def __init__(self, out, psi, pcr_pid, pids, offset):
        self.out, self.psi, self.pcr_pid, self.pids, self.offset = out, psi, pcr_pid, pids, offset
        self.cc, self.size = {}, 0

    def raw(self, pkt):
        """Fertiges TS-Paket mit eigenem Zähler ausgeben."""
        pid = (pkt[1] & 31) << 8 | pkt[2]
        c = self.cc[pid] = (self.cc.get(pid, -1) + 1) % 16
        self.out.write(pkt[:3] + bytes([pkt[3] & 0xf0 | c]) + pkt[4:])
        self.size += TS

    def pcr(self, p):
        v = p.pcr if 0 < diff(p.dts, p.pcr) < 3 * HZ else p.dts - HZ // 2
        return b'\x10' + (((v + self.offset) % WRAP) << 15 | 0x7e00).to_bytes(6, 'big')

    def packet(self, p):
        pid, sid = self.pids[p.track]
        if p.key:
            for x in self.psi:
                self.raw(x)
        data = p.payload()
        pts, dts = (p.pts + self.offset) % WRAP, (p.dts + self.offset) % WRAP

        def stamp(f, v):
            return bytes([f << 4 | v >> 29 & 14 | 1, v >> 22 & 255, v >> 14 & 254 | 1, v >> 7 & 255, v << 1 & 254 | 1])
        times = stamp(2, pts) if pts == dts else stamp(3, pts) + stamp(1, dts)
        n = len(data) + 3 + len(times)
        pes = (b'\0\0\1' + bytes([sid]) + (0 if p.video or n > 65535 else n).to_bytes(2, 'big')
               + bytes([0x84, 0x80 if pts == dts else 0xc0, len(times)]) + times + data)
        field = self.pcr(p) if p.video else b''
        if field and self.pcr_pid != pid:  # Uhr auf eigener PID: Paket ohne Inhalt, der Zähler steht dabei still
            self.out.write(bytes([0x47, self.pcr_pid >> 8, self.pcr_pid & 255, 0x20, 183]) + field + b'\xff' * 176)
            self.size += TS
            field = b''
        o, c, hi, lo, end = 0, self.cc.get(pid, -1), pid >> 8, pid & 255, len(pes)
        out = []
        while o < end:
            room = 184 - (len(field) + 1 if field else 0)
            chunk = pes[o:o + room]
            pad = room - len(chunk)
            if field:
                af = bytes([len(field) + pad]) + field + b'\xff' * pad
            elif pad:
                af = bytes([pad - 1]) + (b'\0' + b'\xff' * (pad - 2) if pad > 1 else b'')
            else:
                af = b''
            c = (c + 1) % 16
            out.append(bytes([0x47, (0 if o else 0x40) | hi, lo, (0x30 if af else 0x10) | c]) + af + chunk)
            o += len(chunk)
            field = b''
        self.cc[pid] = c
        self.out.write(b''.join(out))
        self.size += TS * len(out)


def write(files, writer, first, ends=None, pace=None, until=None):
    """Pakete ab dem letzten I-Bild vor der Zeit first (µs, sonst ab dem ersten danach) schreiben. ends: Spur →
    Zeitstempel (mit Versatz), vor dem Schluss ist; until: letzte Zeit (µs).
    Gibt (Beginn in µs, Dauer in s) zurück."""
    start = find_start(files, first, pace)
    if start is None:
        raise Unreadable('kein I-Bild')
    begin, at = start
    last, open_ends, done = None, set(ends or ()), 0
    for f in files:
        for p in packets(f, pace):
            if p.track not in writer.pids or until is not None and p.time > until:
                continue
            if last is None and not (p.key and p.pts == begin):
                continue
            if diff(p.pts, begin) < 0:  # gehört noch vor das erste Bild
                continue
            if ends is not None:
                if p.track not in open_ends:
                    continue
                if diff(p.dts + writer.offset, ends[p.track]) >= -45:
                    open_ends.discard(p.track)
                    continue
            writer.packet(p)
            if pace and writer.size - done >= CHUNK:
                writer.out.flush()
                pace(writer.size - done, writer.out)
                done = writer.size
            if p.video:
                last = p.dts if last is None else max(last, p.dts, key=lambda v: diff(v, begin))
        if ends is not None and not any(t in open_ends for t in ends if writer.pids[t][1] != 0xbd):
            break
    return at, diff(last, begin) / HZ if last is not None else 0.0


def find_start(files, first, pace=None):
    """(pts, Zeit) des I-Bilds, mit dem es losgeht."""
    best = None
    for f in files:
        for p in packets(f, pace):
            if p.key:
                if best is None or p.time <= first:
                    best = (p.pts, p.time)
                if p.time > first:
                    return best
    return best


def digest(data):
    return hashlib.blake2b(data, digest_size=16).digest()


def locate(files, rec, pace=None):
    """Wo beginnt die Aufnahme rec im Puffer? {offset, ends, pids, psi, pcr}: Versatz der Zeitstempel, je Spur der
    erste Zeitstempel der Aufnahme und ihre PIDs. None: nicht gefunden."""
    with open(rec, 'rb') as f:
        head = read_paced(f, pace, READ)
    psi, pcr, kinds = tables(head)
    units = list(pes_units(head))
    video = [u for u in units if kinds.get(u.pid) in VIDEO and u.dts is not None]
    if len(video) < 10:
        return None
    known = {picture(kinds[u.pid], u.data): u for u in video[:200]}
    known.pop(None, None)
    offset, near, votes = None, [], {}
    for f in reversed(files):  # die Aufnahme beginnt gegen Ende
        got = list(packets(f, pace))
        for p in got:
            if p.video:
                u = known.get(picture(p.kind, p.data))
                if u:
                    k = (p.track, u.pid, (u.dts - p.dts) % WRAP)
                    votes[k] = votes.get(k, 0) + 1
        near = got + near
        if votes and max(votes.values()) >= 10:
            break
        near = got
    if not votes or max(votes.values()) < 10:
        return None
    track, pid, offset = max(votes, key=votes.get)
    pids, ends = {track: (pid, video[0].sid)}, {track: video[0].dts}
    for pid in dict.fromkeys(u.pid for u in units if u.pid not in kinds and u.pts is not None):
        mine = [u for u in units if u.pid == pid and u.pts is not None]
        blob = b''.join(u.data for u in mine)
        hits = {}
        for p in near:
            if not p.video and p.track not in pids and diff(p.pts + offset, mine[0].pts) >= 0 and \
                    diff(p.pts + offset, mine[-1].pts) < 0:
                h = hits.setdefault(p.track, [0, 0])
                h[0] += blob.find(p.payload()) >= 0
                h[1] += 1
        for t, (n, total) in hits.items():
            if n >= max(1, 0.8 * total):
                pids[t], ends[t] = (pid, mine[0].sid), mine[0].pts
                break
    # DVB-Untertitel kommen zu selten, um sie wiederzufinden: gleich viele Spuren auf beiden Seiten, gleiche Reihenfolge
    subs, mine = sorted({p.track for p in near if p.kind == DVBSUB}), [k for k, v in kinds.items() if v == DVBSUB]
    if len(subs) == len(mine):
        for t, pid in zip(subs, mine):
            pids[t] = (pid, 0xbd)
            ends[t] = next((u.pts for u in units if u.pid == pid and u.pts is not None), video[0].pts)
    return {'offset': offset, 'ends': ends, 'pids': pids, 'psi': psi, 'pcr': pcr, 'audio': any(
        p.kind in AUDIO and p.track in pids for p in near)}


def join(files, rec, out, first, pace=None):
    """Den Puffer ab der Zeit first (µs) vor die Aufnahme rec setzen und als Datei out schreiben; rec bleibt
    unverändert. Gibt (Beginn in µs, Dauer des Anfangs in s) zurück."""
    loc = locate(files, rec, pace)
    if not loc or not loc['audio']:
        raise LookupError('Anschluss nicht gefunden')
    with open(out, 'wb') as dst, open(rec, 'rb') as src:
        w = Writer(dst, loc['psi'], loc['pcr'], loc['pids'], loc['offset'])
        got = write(files, w, first, loc['ends'], pace)
        waiting = {pid for pid, _sid in loc['pids'].values()}
        head = read_paced(src, pace, READ)
        for o in range(0, len(head) - TS + 1, TS):
            pid = (head[o + 1] & 31) << 8 | head[o + 2]
            if pid in waiting:
                if not head[o + 1] & 0x40:
                    continue  # Rest eines Pakets, das vor der Aufnahme begann – steht vollständig im Anfang
                waiting.discard(pid)
                # der Zähler springt hier: mit einem leeren Paket ankündigen, sonst gilt das erste als beschädigt
                dst.write(bytes([0x47, pid >> 8, pid & 255, 0x20 | (head[o + 3] - 1) & 15, 183, 0x80])
                          + b'\xff' * 182)
            dst.write(head[o:o + TS])
        while True:
            chunk = src.read(CHUNK)
            if not chunk:
                break
            dst.write(chunk)
            if pace:
                pace(2 * len(chunk), dst)
        dst.flush()
        os.fsync(dst.fileno())
    return got

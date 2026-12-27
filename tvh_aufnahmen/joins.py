"""Übergänge in geschnittenen H.264-Aufnahmen glätten.

Viele Sender nummerieren ihre Bilder fortlaufend (pic_order_cnt_lsb, z. B. 0–255 im Kreis) und beginnen nie mit einem
IDR-Bild neu. Fügt man zwei Stellen aneinander, scheint die Nummer in der Hälfte der Fälle rückwärts zu springen: Der
Player hält die neuen Bilder für veraltet und zeigt sie nicht – das Bild steht bis zu 2½ Sekunden, der Ton läuft
weiter. Abhilfe ohne Neukodieren: Die Nummern der ersten 1–3 Abschnitte (je bis zum nächsten I-Bild) nach dem Übergang so
verschieben, dass es dorthin und weiter jeweils weniger als eine halbe Runde vorwärts geht. Die Nummer hat
eine feste Länge, geändert werden also nur einzelne Bits an Ort und Stelle."""
import re

PACKET = 188
TAIL = 6 * 1024 * 1024    # so viel vor dem Übergang lesen (für die letzten Bildnummern) …
HEAD = 24 * 1024 * 1024   # … und höchstens so viel danach (einige I-Bilder)
RECENT = 8  # Bilder
PARTS = 3   # über so viele Abschnitte höchstens verteilen
START = re.compile(b'\x00\x00\x01')
START_SPS = re.compile(b'\x00\x00\x01[\x07\x27\x47\x67]')  # vor jedem I-Bild, an dem man einsteigen kann
CODE = re.compile(b'(?=\x00\x00[\x00-\x03])')


class Bits:
    """Liest Bits aus einer NAL-Einheit; at: Stelle jedes Bytes in den Rohdaten (ohne die eingefügten 03-Bytes)."""
    def __init__(self, raw, pos, length):
        self.data, self.at, zeros = bytearray(), [], 0
        for i in range(pos, min(len(raw), pos + length)):
            b = raw[i]
            if zeros >= 2 and b == 3:
                zeros = 0
                continue
            zeros = zeros + 1 if b == 0 else 0
            self.data.append(b)
            self.at.append(i)
        self.p = 0

    def u(self, n):
        v = 0
        for _i in range(n):
            v = v << 1 | (self.data[self.p >> 3] >> (7 - (self.p & 7)) & 1)
            self.p += 1
        return v

    def ue(self):
        n = 0
        while not self.u(1):
            n += 1
            if n > 32:
                raise ValueError('ue')
        return (1 << n) - 1 + self.u(n)

    def se(self):
        v = self.ue()
        return (v + 1) // 2 if v & 1 else -(v // 2)


def read_sps(raw, pos):
    """Was zum Lesen der Slice-Köpfe nötig ist: (Nummer, Farbebenen getrennt, Bits frame_num, Bits POC, nur Vollbilder);
    None: andere Zählweise (POC-Typ 1/2), da ist nichts zu tun."""
    b = Bits(raw, pos + 1, 400)
    profile = b.u(8)
    b.u(16)
    sid, planes = b.ue(), 0
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = b.ue()
        if chroma == 3:
            planes = b.u(1)
        b.ue()
        b.ue()
        b.u(1)
        if b.u(1):
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last = nxt = 8
                    for _j in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + b.se()) % 256
                        last = nxt or last
    frame_bits = b.ue() + 4
    if b.ue() != 0:
        return None
    poc_bits = b.ue() + 4
    b.ue()
    b.u(1)
    b.ue()
    b.ue()
    return sid, planes, frame_bits, poc_bits, b.u(1)


def video_pid(buf):
    """PID der ersten H.264-Spur aus PAT und PMT; None: keine."""
    pmt = None
    for o in range(0, len(buf) - PACKET + 1, PACKET):
        if buf[o] != 0x47 or not buf[o + 1] & 0x40:
            continue
        pid = (buf[o + 1] & 31) << 8 | buf[o + 2]
        if pid != 0 and pid != pmt:
            continue
        p = o + 4 + (1 + buf[o + 4] if buf[o + 3] & 0x20 else 0)
        p += 1 + buf[p]
        end = min(o + PACKET, p + 3 + ((buf[p + 1] & 15) << 8 | buf[p + 2]) - 4)
        if pid == 0:
            for q in range(p + 8, end - 3, 4):
                if buf[q] << 8 | buf[q + 1]:
                    pmt = (buf[q + 2] & 31) << 8 | buf[q + 3]
                    break
        else:
            q = p + 12 + ((buf[p + 10] & 15) << 8 | buf[p + 11])
            while q < end - 4:
                if buf[q] == 0x1b:
                    return (buf[q + 1] & 31) << 8 | buf[q + 2]
                q += 5 + ((buf[q + 3] & 15) << 8 | buf[q + 4])
            return None
    return None


def pictures(buf, pid):
    """Die PES-Pakete der Spur als (Rohdaten, [(Stelle in den Rohdaten, Stelle in buf), …]) – nur vollständige."""
    raw, spans = None, []
    for o in range(0, len(buf) - PACKET + 1, PACKET):
        if buf[o] != 0x47 or ((buf[o + 1] & 31) << 8 | buf[o + 2]) != pid or not buf[o + 3] & 0x10:
            continue
        p = o + 4 + (1 + buf[o + 4] if buf[o + 3] & 0x20 else 0)
        if buf[o + 1] & 0x40:
            if raw is not None:
                yield raw, spans
            raw, spans = bytearray(), []
            p += 9 + buf[p + 8]
        if raw is None or p >= o + PACKET:
            continue
        spans.append((len(raw), p))
        raw += buf[p:o + PACKET]


class Picture:
    def __init__(self, raw, spans, sps):
        """sps: bekannte Kenndaten (wird ergänzt). slices: [(Bits-Leser, erstes Bit der Nummer, Nummer)]"""
        self.raw, self.spans, self.slices = raw, spans, []
        self.key = self.idr = False
        for m in START.finditer(raw):
            pos = m.end()
            if pos >= len(raw):
                break
            kind = raw[pos] & 31
            if kind == 7:
                sps['sps'] = read_sps(raw, pos)
            elif kind in (1, 5) and sps.get('sps'):
                _sid, planes, frame_bits, poc_bits, frames_only = sps['sps']
                b = Bits(raw, pos + 1, 24)
                b.ue()
                intra = b.ue() % 5 == 2
                if not self.slices:
                    self.key = intra and START_SPS.search(raw) is not None
                b.ue()
                b.u(2 * planes + frame_bits)
                if not frames_only and b.u(1):
                    b.u(1)
                if kind == 5:
                    self.idr = True
                    b.ue()
                self.slices.append((b, b.p, b.u(poc_bits)))

    @property
    def poc(self):
        return self.slices[0][2]

    def shifted(self, r, bits):
        """Rohdaten mit um r verringerten Nummern; None: dabei entstünde ein falscher Startcode."""
        new = bytearray(self.raw)
        for b, p, v in self.slices:
            v = (v - r) % (1 << bits)
            for i in range(bits):
                at, mask = b.at[(p + i) >> 3], 0x80 >> ((p + i) & 7)
                new[at] = new[at] | mask if v >> (bits - 1 - i) & 1 else new[at] & ~mask
            lo, hi = max(0, b.at[0] - 3), b.at[-1] + 3
            if [m.start() for m in CODE.finditer(self.raw[lo:hi])] != [m.start() for m in CODE.finditer(new[lo:hi])]:
                return None
        return new


def unwrap(values, first, size):
    """Nummern im Kreis fortlaufend machen, beginnend bei first."""
    out, last = [], first
    for v in values:
        last += (v - last + size // 2) % size - size // 2
        out.append(last)
    return out


def shifts(before, parts, size):
    """Um wie viel die Nummern der ersten Abschnitte verringert werden können: Listen mit einem Wert je Abschnitt, das
    Beste zuerst; []: nicht nötig oder nicht möglich. before: Nummern vor dem Übergang, parts: die der Abschnitte
    danach (je bis zum nächsten I-Bild). Reicht einer nicht, wird stufenweise über mehrere verteilt."""
    # Der Player vergleicht mit dem letzten Bild, das anderen als Vorlage dient – das kann eins der letzten paar sein,
    # nicht unbedingt das mit der höchsten Nummer
    half, b = size // 2, unwrap(before, before[0], size)
    last, spread = max(b), max(b) - min(b[-RECENT:])
    jump = (parts[0][0] - last) % size or size
    if jump + spread < half:
        return []
    seq, room = [unwrap(parts[0], parts[0][0], size)], []
    for x in parts[1:]:
        x = unwrap(x, seq[-1][-1], size)
        room.append(half - 2 - (x[0] - min(seq[-1][-RECENT:])))  # so viel weiter darf der nächste Abschnitt springen
        seq.append(x)
    lo, hi = jump + spread - half + 2, jump - 2
    for m in range(1, len(parts)):
        good = []
        for r in range(lo + lo % 2, hi + 1, 2):
            rs = [r * (m - i) // m // 2 * 2 for i in range(m)] + [0]
            if all(rs[i] - rs[i + 1] <= room[i] for i in range(m)):
                good.append(rs[:-1])
        if good:
            mid = good[len(good) // 2][0]
            return sorted(good, key=lambda rs: abs(rs[0] - mid))
    return []


def smooth(path, at):
    """Übergang an der Stelle at (Byte) der Datei glätten. True: Nummern wurden verschoben."""
    if at % PACKET:
        return False
    with open(path, 'r+b') as f:
        f.seek(max(0, at - TAIL) // PACKET * PACKET)
        tail = f.read(at - f.tell())
        head = f.read(HEAD // PACKET * PACKET)
        pid = video_pid(head)
        if pid is None:
            return False
        sps, parts = {}, []
        for raw, spans in pictures(head, pid):
            p = Picture(raw, spans, sps)
            if not p.slices:
                continue
            if p.idr or p.key and len(parts) > PARTS:
                break
            if p.key or not parts:
                parts.append([])
            parts[-1].append(p)
        else:
            parts = parts[:-1]  # der letzte Abschnitt ist womöglich nicht ganz gelesen
        if len(parts) < 2 or not sps.get('sps'):
            return False
        before = [p.poc for p in (Picture(r, s, sps) for r, s in list(pictures(tail, pid))[-40:]) if p.slices]
        bits = sps['sps'][3]
        if not before:
            return False
        for rs in shifts(before, [[p.poc for p in x] for x in parts], 1 << bits):
            todo = [(p, p.shifted(r, bits)) for x, r in zip(parts, rs) for p in x]
            if any(data is None for _p, data in todo):
                continue
            for p, data in todo:
                for i, (o, pos) in enumerate(p.spans):
                    end = p.spans[i + 1][0] if i + 1 < len(p.spans) else len(data)
                    if data[o:end] != p.raw[o:end]:
                        f.seek(at + pos)
                        f.write(data[o:end])
            return True
    return False

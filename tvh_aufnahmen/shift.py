"""Zurückspulen und lange Pausen im Live-Player: Neben der gewöhnlichen Wiedergabe (player.py) hält das Tool den Sender
über HTSP mit Timeshift offen (htsp.py). TVHeadend schreibt dann denselben Puffer wie für Kodi; abgespielt wird
daraus erst, wenn jemand zurückspult. So bleibt der übliche Weg unverändert, und ohne nutzbaren Timeshift fehlt nur
die Leiste zum Spulen. Nebenbei gilt damit auch für den Player „von Anfang an aufnehmen“ (timeshift.py)."""
import os
import re
import threading
import time
import urllib.parse

from . import htsp
from .i18n import _
from .player import STREAM_WEIGHT, stream
from .timeshift import name_time, read_dir
from .tsbuffer import CHUNK, VIDEO, Unreadable, Writer, make_tables, parse
from .tvh import entry_info

PORT = 9982
IDLE = 300        # so viele Sekunden ohne Lebenszeichen vom Browser, dann den Tuner freigeben
LIVE_GAP = 3      # so nah an „jetzt“ wird aus dem Puffer höchstens gespielt
HEAD = 8 * CHUNK  # darin kommen alle Spuren vor


def follow(folder, first, alive):
    """Pakete des wachsenden Puffers ab dem letzten I-Bild vor der Zeit first (µs) – am Ende wartet es auf neue.
    alive(): soll es noch weitergehen?"""
    files = read_dir(folder)[0]
    if not files:
        return
    path = max((f for f in files if name_time(f) * 1e6 <= first), key=name_time, default=files[0])
    wait = []  # ab dem letzten I-Bild, solange first noch nicht erreicht ist
    while path:
        try:
            f = open(path, 'rb')
        except FileNotFoundError:  # gerade gelöscht, weil der Puffer voll ist: beim nächsten weiter
            path = after(folder, path)
            continue
        with f:
            buf, following = b'', None
            while alive():
                chunk = f.read(4 * CHUNK)
                if chunk:
                    buf += chunk
                    used = 0
                    for p, used in parse(buf):
                        if p is None:
                            continue
                        if wait is None:
                            yield p
                            continue
                        if p.time > first and wait:
                            yield from wait
                            wait = None
                            yield p
                            continue
                        if p.key:
                            wait = [p]
                        elif wait:
                            wait.append(p)
                    buf = buf[used:]
                elif following:  # die nächste Datei gab es schon vor dem letzten Lesen – hier kommt nichts mehr
                    break
                else:
                    following = after(folder, path)
                    if not following:
                        if wait:  # am Ende des Puffers angekommen
                            yield from wait
                            wait = None
                        if not os.path.isdir(folder):
                            return
                        time.sleep(0.1)
            else:
                return
            path = following


def after(folder, path):
    return min((f for f in read_dir(folder)[0] if name_time(f) > name_time(path)), key=name_time, default=None)


def kinds_of(path):
    """{Spur: Art} aus dem Anfang einer Datei."""
    with open(path, 'rb') as f:
        out = {}
        for p, _end in parse(f.read(HEAD)):
            if p:
                out.setdefault(p.track, p.kind)
        return out


class Shift:
    def __init__(self, app):
        self.app, self.lock, self.sessions = app, threading.RLock(), {}

    def enabled(self):
        return bool(self.app.cfg.get('timeshift_player', True) and self.app.timeshift.root())

    def check(self, cid):
        if not re.fullmatch(r'[a-z0-9]{8,32}', cid or ''):
            raise ValueError(_('srv.bad_id'))
        return cid

    def begin(self, cid, uuid):
        """Der Player cid sieht den Sender uuid: Puffer beginnen (oder weiterlaufen lassen)."""
        self.check(cid)
        if not re.fullmatch(r'[0-9a-f]{32}', uuid or ''):
            raise ValueError(_('srv.bad_channel'))
        self.leave(cid, uuid)
        if not self.enabled():
            return {'active': False}
        with self.lock:
            s = self.sessions.get(cid)
            if not s:
                try:
                    s = self.open(uuid)
                except (OSError, LookupError, ValueError) as e:  # kein HTSP, kein Recht …: Player ohne Zurückspulen
                    print('Timeshift im Player: %s' % e, flush=True)
                    return {'active': False}
                self.sessions[cid] = s
                threading.Thread(target=self.reap, args=(cid, s), daemon=True).start()
        return self.status(cid)

    def open(self, uuid):
        root, tvh, cfg = self.app.timeshift.root(), self.app.tvh, self.app.cfg
        chan = entry_info(tvh, uuid).get('name')
        s = {'uuid': uuid, 'seen': time.time(), 'plays': 0, 'began': None, 'epoch': None, 'dir': None, 'root': root,
             'before': set(os.listdir(root)) if os.path.isdir(root) else set()}
        sub = htsp.Subscription(urllib.parse.urlsplit(tvh.url).hostname, int(cfg.get('htsp_port') or PORT), cfg.get('user'),
                                cfg.get('password'), 'tvh-aufnahmen Player', 24 * 3600, STREAM_WEIGHT,
                                lambda: s.update(began=time.time(), epoch=time.time()), self.app.timeshift.on_demand())
        s['sub'] = sub
        try:
            sub.subscribe(uuid, chan)
        except (OSError, ValueError):
            sub.close()
            raise
        return s

    def reap(self, cid, s):
        """Beenden, wenn der Browser sich nicht mehr meldet (Fenster weg, Handy aus) oder TVHeadend aufhört."""
        while s['sub'].alive and (s['plays'] or time.time() - s['seen'] < IDLE):
            time.sleep(5)
        s['sub'].close()
        with self.lock:
            if self.sessions.get(cid) is s:
                del self.sessions[cid]

        # TVHeadend löscht den Puffer; wurde gerade noch daraus gelesen, bleibt auf manchen Platten (NTFS) der leere
        # Ordner stehen. rmdir entfernt ihn nur, wenn er wirklich leer ist.
        for _i in range(15):
            time.sleep(2)
            try:
                os.rmdir(s['dir'] or '')
            except FileNotFoundError:
                return
            except OSError:
                pass

    def leave(self, cid, uuid=None):
        """Puffer beenden – außer der Player bleibt bei diesem Sender."""
        with self.lock:
            s = self.sessions.get(cid)
            if s and s['uuid'] != uuid:
                del self.sessions[cid]
                s['sub'].close()
        return {'ok': True}

    def folder(self, s):
        """Der Ordner des Puffers: der, den TVHeadend seit unserer Anmeldung angelegt hat. Kam gleichzeitig ein anderer
        Zuschauer dazu, entscheidet der Beginn."""
        if s['dir'] or not s['began']:
            return s['dir']
        new, taken = [], {x['dir'] for x in list(self.sessions.values())}
        try:
            for n in set(os.listdir(s['root'])) - s['before']:
                if os.path.join(s['root'], n) in taken:
                    continue
                files, start = read_dir(os.path.join(s['root'], n))
                if files:
                    new.append((os.path.join(s['root'], n), start or os.path.getmtime(files[0])))
        except OSError:
            return None
        if len(new) > 1:  # erst entscheiden, wenn der genaue Beginn feststeht
            if time.time() - s['began'] < 75:
                return None
            new = [x for x in new if abs(x[1] - s['began']) < 3]
        if len(new) == 1:
            s['dir'] = new[0][0]
        return s['dir']

    def span(self, s):
        """(Beginn, Ordner, Zeitpunkt der ersten Datei) des Puffers – None, solange es ihn nicht gibt."""
        folder = self.folder(s)
        files, start = read_dir(folder) if folder else ([], None)
        if not files:
            return None
        if start and abs(start - s['began']) > 5:  # doch der Puffer eines anderen, der im selben Augenblick begann
            s['before'].add(os.path.basename(folder))
            s['dir'] = None
            return None
        if start:
            s['epoch'] = start
        return s['epoch'] + name_time(files[0]), folder, s['epoch']

    def status(self, cid):
        s = self.sessions.get(self.check(cid))
        if not s or not s['sub'].alive:
            return {'active': False}
        s['seen'] = time.time()
        span = self.span(s)
        return {'active': True, 'uuid': s['uuid'], 'now': time.time(), 'from': span and span[0]}

    def play(self, handler, cid, at, quality):
        s = self.sessions.get(self.check(cid))
        span = s and self.span(s)
        if not span:
            raise ValueError(_('srv.ts_gone'))
        begin, folder, epoch = span
        at = max(begin, min(at, time.time() - LIVE_GAP))
        files = read_dir(folder)[0]
        tracks = self.app.timeshift.tracks(s['uuid'], files, kinds_of(files[0]))
        video = {2: 'mpeg2video', 27: 'h264', 36: 'hevc'}[VIDEO[next(t['kind'] for t in tracks if t['kind'] in VIDEO)]]
        s['plays'] += 1
        going = [True]

        def feed(out):
            pcr = next(t['pid'] for t in tracks if t['kind'] in VIDEO)
            w = Writer(out, make_tables(tracks, pcr), pcr, {t['track']: (t['pid'], t['sid']) for t in tracks}, 0)
            try:
                for p in follow(folder, (at - epoch) * 1e6, lambda: going[0] and s['sub'].alive):
                    if p.track in w.pids:
                        w.packet(p)
            except (OSError, Unreadable, ValueError):
                pass  # Player zu oder Puffer weg
            finally:
                try:
                    out.close()
                except OSError:
                    pass
        try:
            stream(handler, 'pipe:0', video, None, quality, feed=feed)
        finally:
            going[0] = False
            s['plays'] -= 1
            s['seen'] = time.time()

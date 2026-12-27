"""I-Bild-Verzeichnis je Aufnahme: alle Zeiten der Schlüsselbilder (Sekunden ab Dateianfang), einmal für die ganze
Datei ermittelt – danach braucht der Schnittmarken-Dialog (marks.keyframes) keine ffprobe-Abfrage mehr je Sprung.

Angelegt nach jeder Werbesuche (ads.py), nach dem Schneiden für die neue Datei (cutter.py) und – fehlt es noch –
beim Öffnen des Dialogs im Hintergrund. Gilt nur, solange Größe und Änderungszeit der Datei gleich sind."""
import bisect
import hashlib
import json
import os
import subprocess
import threading
import time

from . import idle
from .ads import probe

DIR = os.path.expanduser('~/.cache/tvh-aufnahmen/ibilder')
MEM_MAX = 8  # so viele Verzeichnisse im Speicher halten


def stamp(fn):
    st = os.stat(fn)
    return [st.st_size, int(st.st_mtime)]


IDLE = None  # in cli.py gesetzt: Grund, warum gerade nichts im Hintergrund laufen soll (idle.busy), sonst None


def scan(fn, check=None):
    """Alle I-Bild-Zeiten der Datei (nur Paket-Kennzeichen lesen, nichts dekodieren) – mit niedrigster Priorität.
    check(): alle paar Sekunden gefragt; ist etwas los, wird ffprobe angehalten, bis wieder Leerlauf ist."""
    base = probe(fn)[2]
    p = subprocess.Popen(['nice', '-n', '19', 'ionice', '-c', '3', 'ffprobe', '-v', 'quiet', '-select_streams', 'v:0',
                          '-show_entries', 'packet=pts_time,flags', '-of', 'csv=p=0', fn],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    keys, last = set(), time.time()
    with idle.background(p):
        for line in p.stdout:
            if check and time.time() - last > idle.CHECK:
                idle.hold(p, check)
                last = time.time()
            a, _, flags = line.partition(',')
            if 'K' in flags and a not in ('', 'N/A'):
                keys.add(round(float(a) - base, 3))
        p.wait()
    return sorted(keys)


class KeyIndex:
    def __init__(self, folder=DIR):
        self.folder = folder
        self.lock = threading.Lock()
        self.mem = {}       # Datei → (Stempel, Liste)
        self.busy = set()   # gerade angelegt
        self.queue = []
        self.wake = threading.Event()
        threading.Thread(target=self.worker, daemon=True).start()

    def file(self, fn):
        return os.path.join(self.folder, hashlib.sha1(fn.encode()).hexdigest() + '.json')

    def load(self, fn):
        """I-Bild-Zeiten der Datei oder None (kein oder veraltetes Verzeichnis)."""
        try:
            st = stamp(fn)
        except OSError:
            return None
        with self.lock:
            hit = self.mem.get(fn)
        if hit and hit[0] == st:
            return hit[1]
        try:
            with open(self.file(fn)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return None
        if d.get('stamp') != st or not isinstance(d.get('keys'), list):
            return None
        with self.lock:
            if len(self.mem) >= MEM_MAX:
                self.mem.pop(next(iter(self.mem)))
            self.mem[fn] = (st, d['keys'])
        return d['keys']

    def build(self, fn):
        """Verzeichnis anlegen (blockiert, je nach Größe ½–2 Minuten)."""
        st = stamp(fn)
        keys = scan(fn, IDLE)
        if not keys or stamp(fn) != st:  # leer oder Datei hat sich währenddessen geändert (läuft noch)
            return None
        os.makedirs(self.folder, exist_ok=True)
        tmp = self.file(fn) + '.tmp'
        with open(tmp, 'w') as f:
            json.dump({'file': fn, 'stamp': st, 'keys': keys}, f)
        os.replace(tmp, self.file(fn))
        with self.lock:
            self.mem.pop(fn, None)
        return keys

    def build_async(self, fn, front=False):
        """Im Hintergrund anlegen, falls es noch keins gibt (eins nach dem anderen, Doppelte zählen einmal).
        front: als Nächstes – die Aufnahme ist gerade im Schnittmarken-Dialog offen."""
        if not fn or self.load(fn) is not None:
            return
        with self.lock:
            if fn in self.busy or fn in self.queue and not front:
                return
            if fn in self.queue:
                self.queue.remove(fn)
            self.queue.insert(0 if front else len(self.queue), fn)
        self.wake.set()

    def worker(self):
        while True:
            self.wake.wait()
            with self.lock:
                fn = self.queue.pop(0) if self.queue else None
                if not self.queue:
                    self.wake.clear()
                if fn:
                    self.busy.add(fn)
            if not fn:
                continue
            while IDLE and IDLE():  # erst im Leerlauf beginnen
                time.sleep(idle.CHECK)
            try:
                if os.path.isfile(fn) and self.load(fn) is None:
                    self.build(fn)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            finally:
                with self.lock:
                    self.busy.discard(fn)


def window(keys, t, w):
    """Die I-Bild-Zeiten im Bereich t ± w aus einem Verzeichnis (sortierte Liste)."""
    return keys[bisect.bisect_left(keys, t - w):bisect.bisect_right(keys, t + w)]


INDEX = None  # das eine KeyIndex-Objekt des Programms (in cli.py angelegt) – marks.keyframes fragt es


def build_async(fn, front=False):
    if INDEX:
        INDEX.build_async(fn, front)


def catch_up(app, delay=120):
    """Einmal nach dem Start: fehlende Verzeichnisse für Aufnahmen mit erkannter Werbung nachholen (im Leerlauf) –
    dort wird der Vorschlag im Dialog gebraucht."""
    while True:
        time.sleep(delay)
        try:
            entries = app.tvh.entries()
        except (OSError, ValueError):
            continue
        for e in entries:
            if (app.ads.results.get(e['uuid']) or {}).get('ads') and os.path.isfile(e.get('filename') or ''):
                build_async(e['filename'])
        return

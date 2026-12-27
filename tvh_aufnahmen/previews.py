"""Kleine Vorschaubilder für die Zeitleiste des Players: alle STEP Sekunden eins, einmal erzeugt und gespeichert –
nach der Werbesuche neuer Aufnahmen (ads.py, im Leerlauf) oder, fehlen sie noch, beim Öffnen des Players.

Eine Datei je Aufnahme (<uuid>.bin): eine Zeile JSON {"size": Größe der Videodatei, "step": Sekunden, "n": Anzahl},
danach je Bild Nummer und Länge (je 4 Byte) und das JPEG. Bild k steht für k × step Sekunden; Länge 0 = kein Bild.
Die Reihenfolge geht von grob nach fein, damit der Player schon während des Erzeugens überall etwas zeigen kann.

Läuft als eigener Prozess (damit er sich anhalten lässt), ohne Abhängigkeiten direkt als Skript:
  previews.py <Videodatei> <Ziel.bin> <Zwischendatei> <Länge in Sekunden> <gleichzeitig>"""
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

DIR = os.path.expanduser('~/.cache/tvh-aufnahmen/vorschau')
STEP = 10          # Sekunden zwischen zwei Bildern …
COUNT_MAX = 600    # … bei langen Aufnahmen mehr: feiner als die Zeitleiste muss es nicht sein
STRIDES = (6, 3, 1)  # erst jedes 6. Bild (eins je Minute), dann die dazwischen
SCALE = 'scale=160:trunc(80/dar)*2:flags=fast_bilinear,setsar=1'


def order(n):
    """Bildnummern von grob nach fein, jede einmal."""
    out, seen = [], set()
    for s in STRIDES:
        for k in range(0, n, s):
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


def picture(fn, t):
    cmd = ['ffmpeg', '-v', 'quiet', '-nostdin', '-threads', '1', '-skip_frame', 'nokey', '-ss', '%.2f' % t, '-i', fn,
           '-an', '-sn', '-frames:v', '1', '-vf', SCALE, '-q:v', '6', '-f', 'image2pipe', '-c:v', 'mjpeg', '-']
    for _n in range(2):  # angehalten (idle.py) läuft die Frist weiter – dann noch einmal
        try:
            return subprocess.run(cmd, capture_output=True, timeout=30).stdout
        except subprocess.TimeoutExpired:
            pass
    return b''


def build(fn, dst, part, duration, threads, picture=picture):
    step = max(STEP, duration / COUNT_MAX)
    n = max(1, int(duration / step))
    with open(part, 'wb') as f, ThreadPoolExecutor(threads) as pool:
        f.write(json.dumps({'size': os.path.getsize(fn), 'step': round(step, 3), 'n': n}).encode() + b'\n')
        ks = order(n)
        for k, jpg in zip(ks, pool.map(lambda k: picture(fn, k * step), ks)):
            f.write(k.to_bytes(4, 'big') + len(jpg).to_bytes(4, 'big') + jpg)
            f.flush()
    os.replace(part, dst)


class Previews:
    def __init__(self, app, folder=DIR):
        self.app = app
        self.folder = folder
        self.lock = threading.Lock()
        self.job = None  # (uuid, Popen) – beim Öffnen des Players angestoßen

    def enabled(self):
        return bool(self.app.cfg.get('previews', True))

    def path(self, uuid, ext='.bin'):
        return os.path.join(self.folder, os.path.basename(uuid) + ext)

    def ready(self, uuid, fn):
        """Fertig und zu dieser Fassung der Datei gehörig (nach dem Schneiden ist sie eine andere)?"""
        try:
            with open(self.path(uuid), 'rb') as f:
                return json.loads(f.readline())['size'] == os.path.getsize(fn)
        except (OSError, ValueError, KeyError):
            return False

    def command(self, uuid, fn, duration, threads, ext):
        os.makedirs(self.folder, exist_ok=True)
        return ['nice', '-n', '19', 'ionice', '-c', '3', sys.executable, os.path.abspath(__file__), fn,
                self.path(uuid), self.path(uuid, ext), str(duration), str(threads)]

    def running(self, uuid=None):
        j = self.job
        return bool(j and j[1].poll() is None and uuid in (None, j[0]))

    def read(self, uuid, fn, start=0):
        """Für den Player: (Stand, Bytes ab start). Fehlen die Bilder, werden sie jetzt erzeugt; der Player fragt nach,
        bis der Stand nicht mehr „running“ ist."""
        if not self.enabled():
            return 'off', b''
        # erst fragen, dann lesen: wird es dazwischen fertig, holt die nächste Nachfrage den Rest
        if not self.ready(uuid, fn):
            if not start:
                self.begin(uuid, fn)
            state, path = ('running' if self.running(uuid) else 'none'), self.path(uuid, '.part')
            if state == 'none':
                return state, b''
        else:
            state, path = 'done', self.path(uuid)
        try:
            with open(path, 'rb') as f:
                f.seek(start)
                return state, f.read()
        except OSError:
            return state, b''

    def begin(self, uuid, fn):
        from .ads import probe
        from .tvh import running_recordings
        with self.lock:
            if self.running(uuid) or running_recordings(self.app.tvh):  # die Platte gehört der Aufnahme
                return
            if self.running():  # andere Aufnahme geöffnet
                self.job[1].terminate()
                self.job[1].wait()
            duration = probe(fn)[0]
            if not duration:
                return
            try:
                os.remove(self.path(uuid, '.part'))
            except OSError:
                pass
            p = subprocess.Popen(self.command(uuid, fn, duration, 2, '.part'), start_new_session=True)
            self.job = (uuid, p)
        threading.Thread(target=self.watch, args=(p,), daemon=True).start()

    def watch(self, p):
        """Abbrechen, sobald eine Aufnahme beginnt."""
        from . import idle
        from .tvh import running_recordings
        with idle.background(p):
            while True:
                try:
                    p.wait(timeout=10)
                    return
                except subprocess.TimeoutExpired:
                    pass
                try:
                    if running_recordings(self.app.tvh):
                        p.terminate()
                except OSError:
                    pass

    def clean(self, uuids):
        """Bilder gelöschter Aufnahmen und liegen gebliebene Zwischendateien entfernen."""
        try:
            names = os.listdir(self.folder)
        except OSError:
            return
        for name in names:
            path, (uuid, ext) = os.path.join(self.folder, name), os.path.splitext(name)
            try:
                if ext == '.bin' and uuid not in uuids or ext != '.bin' and os.path.getmtime(path) < time.time() - 86400:
                    os.remove(path)
            except OSError:
                pass


if __name__ == '__main__':
    build(sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4]), int(sys.argv[5]))

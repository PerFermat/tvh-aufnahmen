"""Hintergrundarbeit (Werbesuche, I-Bild-Verzeichnis, Schneiden) nur im Leerlauf: keine Aufnahme, keine Wiedergabe,
kein Live-Fernsehen. Die Aufnahmeplatte (oft NTFS über FUSE) kennt keine Platten-Priorität (ionice wirkt nicht) –
ein zweiter Leser lässt bei einer 2,5-Zoll-Platte den Kopf springen und gefährdet die Aufnahme. Laufende Prozesse
werden darum angehalten (SIGSTOP) und danach an derselben Stelle fortgesetzt (SIGCONT)."""
import os
import signal
import threading
import time
from contextlib import contextmanager

from .player import STREAMS
from .tvh import running_recordings

CHECK = 30  # Sekunden zwischen zwei Nachfragen, solange angehalten


def busy(tvh):
    """Warum gerade nichts im Hintergrund laufen soll – 'play', 'rec', 'stream', 'tvh' (nicht erreichbar) – oder
    None im Leerlauf."""
    if STREAMS['n']:
        return 'play'
    try:
        if running_recordings(tvh):
            return 'rec'
        subs = tvh.call('status/subscriptions').get('entries', [])
    except OSError:
        return 'tvh'
    if any(s.get('title') not in ('epggrab', 'scan') for s in subs):
        return 'stream'
    return None


def family(pid):
    """Der Prozess und seine Kinder (etwa ffmpeg unter repeats.py) – Kinder zuerst."""
    out = []
    try:
        for task in os.listdir('/proc/%d/task' % pid):
            with open('/proc/%d/task/%s/children' % (pid, task)) as f:
                for c in f.read().split():
                    out += family(int(c))
    except (OSError, ValueError):
        pass
    return out + [pid]


def signal_all(pid, sig):
    for p in family(pid):
        try:
            os.kill(p, sig)
        except OSError:
            pass


def pause(pid):
    signal_all(pid, signal.SIGSTOP)


def resume(pid):
    signal_all(pid, signal.SIGCONT)


BACK, HELD = set(), set()  # Hintergrundprozesse, die von der Platte lesen; davon wegen Aufnahme/Wiedergabe angehalten
URGENT = {'n': 0, 'lock': threading.RLock()}


@contextmanager
def background(p):
    """Solange p läuft, darf first() ihn anhalten."""
    with URGENT['lock']:
        BACK.add(p.pid)
        if URGENT['n']:
            pause(p.pid)
    try:
        yield p
    finally:
        with URGENT['lock']:
            BACK.discard(p.pid)


@contextmanager
def first():
    """Jemand wartet am Bildschirm auf das Ergebnis: Hintergrundprozesse so lange anhalten, damit sie nicht von
    derselben Platte lesen. Danach laufen sie weiter – außer hold() hält sie ohnehin an."""
    with URGENT['lock']:
        URGENT['n'] += 1
        if URGENT['n'] == 1:
            for pid in BACK:
                pause(pid)
    try:
        yield
    finally:
        with URGENT['lock']:
            URGENT['n'] -= 1
            if not URGENT['n']:
                for pid in BACK - HELD:
                    resume(pid)


def hold(p, check, every=CHECK):
    """Für einen Prozess, der in einem eigenen Faden läuft: ist etwas los (check() ≠ None), ihn anhalten und
    warten, bis wieder Leerlauf ist. Gibt die angehaltene Zeit zurück."""
    if not check or p.poll() is not None or not check():
        return 0
    t0 = time.time()
    with URGENT['lock']:
        HELD.add(p.pid)
        pause(p.pid)
    try:
        while p.poll() is None and check():
            time.sleep(every)
    finally:
        with URGENT['lock']:
            HELD.discard(p.pid)
            if not (URGENT['n'] and p.pid in BACK):  # sonst setzt first() ihn fort
                resume(p.pid)
    return time.time() - t0


def end_orphans(wait=5):
    """Beim Start: Kindprozesse beenden, die einen Neustart per exec (updater.restart, dieselbe Prozessnummer)
    überlebt haben – sonst liefe etwa die alte Werbesuche neben der neuen im selben Ordner weiter. Erst jetzt statt
    vor dem exec, damit kein Thread den Abbruch noch als Ergebnis speichert."""
    kids = family(os.getpid())[:-1]
    for sig in (signal.SIGTERM, signal.SIGCONT):  # angehaltene bekommen SIGTERM erst nach dem Fortsetzen
        for pid in kids:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
    end, killed = time.time() + wait, False
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:  # keine mehr
            return len(kids)
        if pid:
            continue
        if time.time() > end:
            if killed:
                return len(kids)
            killed, end = True, time.time() + wait
            for k in kids:
                try:
                    os.kill(k, signal.SIGKILL)
                except OSError:
                    pass
        time.sleep(0.05)

"""Hintergrundarbeit (Werbesuche, I-Bild-Verzeichnis, Schneiden) nur im Leerlauf: keine Aufnahme, keine Wiedergabe,
kein Live-Fernsehen. Die Aufnahmeplatte (oft NTFS über FUSE) kennt keine Platten-Priorität (ionice wirkt nicht) –
ein zweiter Leser lässt bei einer 2,5-Zoll-Platte den Kopf springen und gefährdet die Aufnahme. Laufende Prozesse
werden darum angehalten (SIGSTOP) und danach an derselben Stelle fortgesetzt (SIGCONT)."""
import os
import signal
import time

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


def pause(pid):
    try:
        os.kill(pid, signal.SIGSTOP)
    except OSError:
        pass


def resume(pid):
    try:
        os.kill(pid, signal.SIGCONT)
    except OSError:
        pass


def hold(p, check, every=CHECK):
    """Für einen Prozess, der in einem eigenen Faden läuft: ist etwas los (check() ≠ None), ihn anhalten und
    warten, bis wieder Leerlauf ist. Gibt die angehaltene Zeit zurück."""
    if not check or p.poll() is not None or not check():
        return 0
    t0 = time.time()
    pause(p.pid)
    try:
        while p.poll() is None and check():
            time.sleep(every)
    finally:
        resume(p.pid)
    return time.time() - t0

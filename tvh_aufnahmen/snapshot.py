"""Standbilder laufender Sender und Dienste (Suchlauf: doppelte Sender vergleichen, neue Sender ansehen).

Der Server öffnet den Sender bzw. Dienst kurz über TVHeadend (abgeschaltete Dienste nur solange eingeschaltet)
und lässt ffmpeg das erste vollständige Bild als kleines JPEG speichern. Immer nur eine Abfrage zugleich, mit niedriger Gewichtung: Aufnahmen und
Wiedergaben verdrängen sie. Ein Bild gilt MAX_AGE Sekunden, dann wird es beim nächsten Abruf erneuert."""
import json
import os
import re
import shutil
import subprocess
import threading
import time

CACHE = os.path.expanduser('~/.cache/tvh-aufnahmen/standbild')
MAX_AGE = 50
WEIGHT = 30  # unter Aufnahmen und Wiedergabe (STREAM_WEIGHT 100), über dem EPG-Sammler
READ_SECONDS, READ_BYTES = 12, 16 << 20  # so lange höchstens auf ein Bild warten
LOCK = threading.Lock()


def snapshot(tvh, kind, uuid):
    """Pfad zum JPEG eines Senders (kind='channel') oder Dienstes (kind='service') oder None."""
    if kind not in ('channel', 'service') or not re.fullmatch(r'[0-9a-f]{32}', uuid or ''):
        return None
    out = os.path.join(CACHE, '%s-%s.jpg' % (kind, uuid))
    fresh = lambda: os.path.exists(out) and time.time() - os.path.getmtime(out) < MAX_AGE
    if fresh():
        return out if os.path.getsize(out) else None
    if not shutil.which('ffmpeg') or not LOCK.acquire(timeout=40):
        return out if os.path.exists(out) and os.path.getsize(out) else None
    try:
        if fresh():  # inzwischen von einer anderen Anfrage erneuert
            return out if os.path.getsize(out) else None
        os.makedirs(CACHE, exist_ok=True)
        tmp = out + '.tmp.jpg'
        # Dienste ohne Sender sind in TVHeadend meist abgeschaltet („No service enabled“) – kurz ein- und
        # danach wieder ausschalten
        off = kind == 'service' and not service_enabled(tvh, uuid)
        if off:
            tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'enabled': 1}))
        try:
            grab(tvh, '/stream/%s/%s?profile=pass&weight=%d' % (kind, uuid, WEIGHT), tmp)
        finally:
            if off:
                tvh.call('idnode/save', node=json.dumps({'uuid': uuid, 'enabled': 0}))
        if os.path.exists(tmp) and os.path.getsize(tmp):
            os.replace(tmp, out)
            return out
        if os.path.exists(tmp):
            os.remove(tmp)
        open(out, 'wb').close()  # merken, dass es gerade nicht ging (kein Bild, Tuner belegt …)
        return None
    finally:
        LOCK.release()


def service_enabled(tvh, uuid):
    entry = (tvh.call('idnode/load', uuid=uuid).get('entries') or [{}])[0]
    return bool(next((p.get('value') for p in entry.get('params', []) if p.get('id') == 'enabled'), False))


def grab(tvh, path, target):
    """Stream lesen und an ffmpeg geben, bis es ein Bild geschrieben hat (oder die Zeit um ist)."""
    proc = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', 'pipe:0', '-frames:v', '1', '-vf', 'yadif=0,scale=320:-2',
                             '-q:v', '5', '-y', target], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    start, total = time.time(), 0
    try:
        with tvh.opener.open(tvh.url + path, timeout=15) as r:
            while proc.poll() is None and time.time() - start < READ_SECONDS and total < READ_BYTES:
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                try:
                    proc.stdin.write(chunk)
                except (BrokenPipeError, OSError):
                    break
    except OSError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

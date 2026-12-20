"""Zugriff auf die HTTP-API von TVHeadend 4.3."""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .i18n import _


class Utf8DigestAuthHandler(urllib.request.HTTPDigestAuthHandler):
    """Wie HTTPDigestAuthHandler, aber mit UTF-8 statt ASCII – sonst scheitern
    Benutzer oder Passwörter mit Umlauten."""
    ALGOS = {'MD5': hashlib.md5, 'SHA': hashlib.sha1, 'SHA-256': hashlib.sha256}

    def get_algorithm_impls(self, algorithm):
        algo = self.ALGOS.get(algorithm.upper())
        if algo is None:
            raise ValueError(_('srv.digest', algo=algorithm))
        H = lambda x: algo(x.encode('utf-8')).hexdigest()
        KD = lambda s, d: H('%s:%s' % (s, d))
        return H, KD


# Listen, die viele Anfragen kurz hintereinander brauchen (Programm, Konflikte, Suchlauf …): einige Sekunden
# gemerkt. Jede schreibende Anfrage leert den Speicher, damit Änderungen sofort sichtbar sind.
CACHED = {'channel/grid', 'mpegts/service/grid', 'channeltag/grid'}
CACHE_SECONDS = 5
WRITES = ('idnode/save', 'idnode/delete', '/create', 'mpegts/network/scan')


class Tvh:
    def __init__(self, url, user, password):
        self.url = url.rstrip('/')
        self.mgr = None
        if user:
            self.mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            self.mgr.add_password(None, self.url, user, password or '')
        self.local = threading.local()
        self.cache, self.cache_lock = {}, threading.Lock()  # (Pfad, Parameter) → (Zeit, Antworttext)

    @property
    def opener(self):
        """Je Thread ein eigener Opener: Der Digest-Handler zählt Wiederholungen in einem gemeinsamen Zähler.
        Bei vielen gleichzeitigen Anfragen (z. B. alle Senderlogos) überschreitet er sonst die Grenze von 5 und
        jede weitere Anfrage scheitert mit „digest auth failed“, bis das Programm neu startet."""
        if not hasattr(self.local, 'opener'):
            handlers = ([Utf8DigestAuthHandler(self.mgr), urllib.request.HTTPBasicAuthHandler(self.mgr)]
                        if self.mgr else [])
            self.local.opener = urllib.request.build_opener(*handlers)
        return self.local.opener

    def call(self, path, **params):
        key = (path, tuple(sorted(params.items()))) if path in CACHED else None
        if key:
            with self.cache_lock:
                hit = self.cache.get(key)
            if hit and time.time() - hit[0] < CACHE_SECONDS:
                return json.loads(hit[1])  # jedes Mal neu geparst – Aufrufer dürfen das Ergebnis verändern
        elif any(w in path for w in WRITES):
            with self.cache_lock:
                self.cache.clear()
        data = urllib.parse.urlencode(params).encode()
        with self.opener.open(self.url + '/api/' + path, data=data, timeout=60) as r:
            body = r.read().decode('utf-8', 'replace')
        if key:
            with self.cache_lock:
                self.cache[key] = (time.time(), body)
        return json.loads(body) if body.strip() else {}

    def get(self, path):
        """Rohdaten außerhalb von /api, z. B. Playlists und Senderlogos."""
        with self.opener.open(self.url + path, timeout=60) as r:
            return r.read(), r.headers.get('Content-Type')

    def entries(self):
        seen = {}
        for grid in ('grid', 'grid_finished', 'grid_failed', 'grid_removed'):
            try:
                res = self.call('dvr/entry/' + grid, limit=100000)
            except urllib.error.HTTPError:
                continue
            for e in res.get('entries', []):
                seen[e['uuid']] = e
        return list(seen.values())

    def channels(self):
        res = self.call('channel/grid', limit=100000)
        chans = [{'uuid': c['uuid'], 'name': c.get('name', '')} for c in res.get('entries', [])]
        return sorted(chans, key=lambda c: c['name'].lower())

def skipped(e):
    """Abgeschalteter (übersprungener) Termin, z. B. einer Serienaufnahme: TVHeadend legt ihn zur Sendezeit unter
    „fehlgeschlagen“ ab („No service enabled“) – das ist kein Fehlschlag und keine fehlende Aufnahme."""
    return e.get('enabled') is False and not e.get('filename')


def entry_info(tvh, uuid):
    res = tvh.call('idnode/load', uuid=uuid)
    if not res.get('entries'):
        raise ValueError(_('srv.rec_not_found'))
    return {p['id']: p.get('value') for p in res['entries'][0]['params']}


def file_moved(tvh, src, dst):
    # TVHeadend 4.3 übernimmt den neuen Pfad, antwortet aber trotzdem mit 404.
    try:
        tvh.call('dvr/entry/filemoved', src=src, dst=dst)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def running_recordings(tvh):
    """Aufnahmen, die gerade laufen (für Status, Suchlauf und die Meldung „alle Tuner belegt“)."""
    return [e for e in tvh.call('dvr/entry/grid_upcoming', limit=1000).get('entries', [])
            if e.get('sched_status') == 'recording']


def icon_file(channel):
    """Logo-Datei eines Senders auf diesem Rechner: TVHeadend setzt „icon“ aus dem Sendericon-Pfad
    (z. B. file:///…/Picon/%C.png) – auch wenn die Datei fehlt. None, wenn es keine lokale Datei ist (anderes
    Schema oder TVHeadend auf einem anderen Rechner)."""
    icon = channel.get('icon') or ''
    if not icon.startswith('file://'):
        return None
    path = urllib.parse.unquote(icon[7:])
    return path if os.path.isdir(os.path.dirname(path)) else None


def icon_url(channel):
    """Adresse des Senderlogos über unseren Server (/api/icon) oder '' – TVHeadend liefert „imagecache/<n>“.
    Fehlt die Logo-Datei, '' statt eines kaputten Bildes."""
    f = icon_file(channel)
    if f and not os.path.isfile(f):
        return ''
    m = re.fullmatch(r'imagecache/(\d+)', channel.get('icon_public_url') or '')
    return '/api/icon?id=' + m.group(1) if m else ''

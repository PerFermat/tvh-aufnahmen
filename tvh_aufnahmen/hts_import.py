"""Daten von Aufnahmen aus einer Sicherung des TVHeadend-Ordners (.hts) lesen – für „Nicht eingetragene Dateien“
(Felder ausfüllen, dann eintragen) und den Reiter „Metadaten“ (Titel, Untertitel, Beschreibung zurückholen).

TVHeadend speichert jede Aufnahme als eigene JSON-Datei <Ordner>/dvr/log/<uuid> mit Titel, Untertitel und
Beschreibung (die EPG-Texte), Sender, Zeiten, Angesehen-Stand und den Dateien. Gelesen wird aus einem Ordner
(Kopie von .hts) oder einem Archiv (.tar, .tar.gz/.tgz, .zip), nur lesend und ohne zu entpacken. Zugeordnet wird
in der Oberfläche über den Dateinamen (bei mehreren gleichnamigen über die Größe)."""
import json
import os
import re
import tarfile
import zipfile

from .i18n import _

# Einträge heißen wie ihre uuid – meist unter dvr/log/, aber auch einzeln kopiert. Andere Dateien mit uuid-Namen
# (Sender, Tuner …) fallen später heraus: ohne „files“ und Titel ist es keine Aufnahme (slim)
ENTRY_RE = re.compile(r'(?:^|/)[0-9a-f]{32}$')
MAX_SIZE = 1 << 20      # Byte je Eintrag höchstens
MAX_ENTRIES = 50000


def _load(data):
    try:
        d = json.loads(data.decode('utf-8', 'replace'))
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def read_entries(path):
    """Alle Aufnahme-Einträge (dvr/log) aus einem Ordner oder Archiv – kaputte werden übersprungen."""
    out = []

    def add(data):
        if len(out) >= MAX_ENTRIES:
            return
        d = _load(data)
        if d is not None and ('files' in d or 'title' in d):  # Sender, Dienste … mit uuid-Namen nicht mitzählen
            out.append(d)

    if os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            for f in files:
                p = os.path.join(root, f)
                if ENTRY_RE.search(p.replace(os.sep, '/')) and os.path.getsize(p) <= MAX_SIZE:
                    with open(p, 'rb') as fh:
                        add(fh.read())
    elif zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as z:
                for i in z.infolist():
                    if not i.is_dir() and ENTRY_RE.search(i.filename) and i.file_size <= MAX_SIZE:
                        add(z.read(i))
        except (zipfile.BadZipFile, OSError) as e:
            raise ValueError(_('srv.hts_bad_archive', err=e))
    else:
        try:
            with tarfile.open(path, 'r:*') as tar:
                for m in tar:  # der Reihe nach – auch große Archive (mit epgdb, imagecache) ohne alles zu laden
                    if m.isfile() and ENTRY_RE.search(m.name) and m.size <= MAX_SIZE:
                        add(tar.extractfile(m).read())
        except (tarfile.TarError, EOFError, OSError) as e:
            raise ValueError(_('srv.hts_bad_archive', err=e))
    if not out:
        raise ValueError(_('srv.hts_no_entries'))
    return out


def text(v):
    """TVHeadend speichert Texte je Sprache ({"ger": …}) – den ersten nehmen."""
    if isinstance(v, dict):
        return next((x for x in v.values() if isinstance(x, str) and x), '')
    return v if isinstance(v, str) else ''


def slim(e):
    """Was die Oberfläche zum Zuordnen und Ausfüllen braucht – je Eintrag mit Datei: Dateiname, Größe, Texte,
    Sender, Zeiten (Sendung plus Vor-/Nachlauf) und Angesehen-Stand."""
    files = [f for f in e.get('files') or [] if isinstance(f, dict) and f.get('filename')]
    if not files:
        return None
    num = lambda k: int(e.get(k) or 0) if str(e.get(k) or 0).lstrip('-').isdigit() else 0  # noqa: E731
    ep = e.get('episode')
    return {'name': os.path.basename(files[0]['filename']), 'size': files[0].get('size') or 0,
            'title': text(e.get('title')), 'subtitle': text(e.get('subtitle')),
            'description': text(e.get('description')), 'channelname': e.get('channelname') or '',
            'start': num('start'), 'stop': num('stop'), 'start_extra': num('start_extra'),
            'stop_extra': num('stop_extra'), 'playcount': num('playcount'), 'playposition': num('playposition'),
            'episode': ep if isinstance(ep, dict) else None}  # Staffel/Folge


def load(path):
    """Einträge mit Datei aus einem Ordner oder Archiv (siehe read_entries), schlank für die Oberfläche."""
    entries = read_entries(path)
    out = [x for x in (slim(e) for e in entries) if x and x['title']]
    if not out:
        raise ValueError(_('srv.hts_no_entries'))
    return {'entries': out, 'total': len(entries)}


def subdirs(path):
    """Unterordner (ohne versteckte) für die Ordnerauswahl."""
    path = os.path.abspath(path or '/')
    if not os.path.isdir(path):
        raise ValueError(_('srv.file_not_found'))
    try:
        names = sorted((n for n in os.listdir(path) if not n.startswith('.') and os.path.isdir(os.path.join(path, n))),
                       key=str.lower)
    except OSError as e:
        raise ValueError(str(e))
    return {'path': path, 'parent': os.path.dirname(path) if path != '/' else None, 'dirs': names}

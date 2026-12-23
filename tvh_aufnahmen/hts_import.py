"""Aufnahmen aus einer Sicherung des TVHeadend-Ordners (.hts) übernehmen – ohne Komplett-Wiederherstellung.

TVHeadend speichert jede Aufnahme als eigene JSON-Datei <Ordner>/dvr/log/<uuid> mit Titel, Untertitel und
Beschreibung (die EPG-Texte), Sender, Zeiten, Angesehen-Stand und den Dateien. Gelesen wird aus einem Ordner
(Kopie von .hts) oder einem Archiv (.tar, .tar.gz/.tgz, .zip), nur lesend und ohne zu entpacken. Die Videodateien
werden in einem wählbaren Ordner gesucht (alter Pfad, sonst gleicher Name, bei mehreren gleiche Größe).

Das Ergebnis hat das Export-Format von transfer.py (nur „recordings“) – Vorschau und Anlegen laufen dann über den
vorhandenen Import (transfer.plan_import): Sender über den Namen, schon Vorhandenes wird erkannt."""
import json
import os
import re
import tarfile
import zipfile

from .files import scan
from .i18n import _
from .recordings import COPY_FIELDS
from .transfer import FORMAT

ENTRY_RE = re.compile(r'(?:^|/)dvr/log/[0-9a-f]{32}$')
MAX_SIZE = 1 << 20      # Byte je Eintrag höchstens
MAX_ENTRIES = 50000
TEXTS = ('title', 'subtitle', 'description')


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
        if d is not None:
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


def file_index(search_dir):
    """Videodateien im Ordner: Dateiname → [(Pfad, Größe)]."""
    idx = {}
    for p in scan(search_dir):
        try:
            idx.setdefault(os.path.basename(p), []).append((p, os.path.getsize(p)))
        except OSError:
            continue
    return idx


def find_file(old, size, idx):
    """Wo liegt die Datei jetzt? Alter Pfad, sonst gleicher Name im Ordner (bei mehreren die gleich große);
    None = nicht gefunden."""
    if old and os.path.isfile(old):
        return old
    hits = idx.get(os.path.basename(old or ''), [])
    if len(hits) > 1 and size:
        same = [p for p, s in hits if s == size]
        if same:
            return same[0]
    return hits[0][0] if hits else None


def to_export(entries, search_dir):
    """Einträge mit Datei → Export-Format (transfer.FORMAT, nur Aufnahmen) und Zählung."""
    idx = file_index(search_dir) if search_dir else {}
    recs, stats = [], {'entries': len(entries), 'found': 0, 'missing': 0, 'no_file': 0}
    for e in entries:
        files = [f for f in e.get('files') or [] if isinstance(f, dict) and f.get('filename')]
        if not files:
            stats['no_file'] += 1  # geplant, fehlgeschlagen oder entfernt
            continue
        old = files[0]['filename']
        fn = find_file(old, files[0].get('size'), idx)
        stats['found' if fn else 'missing'] += 1
        rec = {k: e[k] for k in COPY_FIELDS if k != 'channel' and e.get(k) not in (None, '', [], {})}
        for k in TEXTS:
            v = e.get(k)
            if isinstance(v, str) and v:
                v = {'ger': v}
            if isinstance(v, dict) and v:
                rec[k] = v
        rec['filename'] = fn or old
        recs.append(rec)
    recs.sort(key=lambda r: r.get('start') or 0)
    return {'format': FORMAT, 'version': 1, 'recdir': '', 'source': 'hts', 'recordings': recs}, stats


def read(path, search_dir):
    if not search_dir or not os.path.isdir(search_dir):
        raise ValueError(_('srv.hts_no_dir'))
    data, stats = to_export(read_entries(path), search_dir)
    return {'data': data, 'stats': stats}


def subdirs(path):
    """Unterordner (ohne versteckte) für die Ordnerauswahl."""
    path = os.path.abspath(path or '/')
    if not os.path.isdir(path):
        raise ValueError(_('srv.hts_no_dir'))
    try:
        names = sorted((n for n in os.listdir(path) if not n.startswith('.') and os.path.isdir(os.path.join(path, n))),
                       key=str.lower)
    except OSError as e:
        raise ValueError(str(e))
    return {'path': path, 'parent': os.path.dirname(path) if path != '/' else None, 'dirs': names}

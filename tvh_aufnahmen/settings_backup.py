"""Einstellungen der Oberfläche sichern und wiederherstellen (Favoriten, Kategorien, Benachrichtigung …).

Die Komplettsicherung (backup.py) umfasst nur den Ordner von TVHeadend; die Einstellungsdatei dieses Programms
(~/.config/tvh-aufnahmen.json) liegt woanders. Die nächtliche Sicherung legt sie deshalb zusätzlich als
tvh-aufnahmen-einstellungen-<Datum>.json in den Sicherungsordner – ohne Geheimnisse (Passwort, Benutzer,
Anmeldeschlüssel, Trakt-ID), denn der Ordner liegt oft auf einer Platte, die alle lesen dürfen.
Beim Wiederherstellen bleiben Geheimnisse und die Verbindung (TVHeadend-Adresse, Ordner) dieses Rechners."""
import json
import os
import re
import time

from . import __version__
from .i18n import _

SECRET = ('password', 'users', 'auth_secret', 'trakt_id', 'rss_key')
LOCAL = ('tvh', 'user', 'tvhconf', 'recdir', 'autobackup')  # gehören zu diesem Rechner – mitgesichert nur zur Info
FILE = re.compile(r'^tvh-aufnahmen-einstellungen-\d{4}-\d{2}-\d{2}\.json$')
KIND = 'tvh-aufnahmen-settings'


def file_name(day=None):
    return 'tvh-aufnahmen-einstellungen-%s.json' % (day or time.strftime('%Y-%m-%d'))


def export_settings(cfg):
    return {'kind': KIND, 'version': __version__, 'created': time.strftime('%Y-%m-%d %H:%M'),
            'settings': {k: v for k, v in cfg.items() if k not in SECRET}}


def write_settings(cfg, folder, day=None):
    path = os.path.join(folder, file_name(day))
    with open(path + '.tmp', 'w') as f:
        json.dump(export_settings(cfg), f, ensure_ascii=False, indent=1)
    os.replace(path + '.tmp', path)
    return path


def saved_files(folder):
    """Gesicherte Einstellungsdateien im Sicherungsordner, neueste zuerst."""
    if not folder or not os.path.isdir(folder):
        return []
    names = sorted((f for f in os.listdir(folder) if FILE.match(f)), reverse=True)
    out = []
    for n in names:
        p = os.path.join(folder, n)
        try:
            with open(p) as f:
                fav = (json.load(f).get('settings') or {}).get('favorites') or {}
        except (OSError, ValueError, AttributeError):
            fav = {}
        out.append({'name': n, 'mtime': int(os.path.getmtime(p)), 'size': os.path.getsize(p),
                    'favorites': len(fav.get('items') or []) if isinstance(fav, dict) else 0})
    return out


def restore_settings(app, data):
    """Gesicherte Einstellungen übernehmen – außer Geheimnissen und der Verbindung dieses Rechners."""
    if not isinstance(data, dict) or data.get('kind') != KIND or not isinstance(data.get('settings'), dict):
        raise ValueError(_('srv.settings_bad'))
    new = {k: v for k, v in data['settings'].items() if k not in SECRET + LOCAL}
    fav = new.get('favorites')
    if fav is not None and not (isinstance(fav, dict) and isinstance(fav.get('cats', []), list)
                                and isinstance(fav.get('items', []), list)):
        raise ValueError(_('srv.settings_bad'))
    app.change(**new)
    return {'keys': sorted(new), 'favorites': len((fav or {}).get('items') or []), 'created': data.get('created')}


def restore_from_folder(app, folder, name):
    if not FILE.match(name or ''):
        raise ValueError(_('srv.settings_bad'))
    try:
        with open(os.path.join(folder, name)) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(_('srv.settings_read', err=e)) from None
    return restore_settings(app, data)

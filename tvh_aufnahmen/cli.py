"""Startparameter auswerten und den Server starten."""
import argparse
import os
import socket
import threading
from http.server import ThreadingHTTPServer

from . import __version__, i18n, idle, keyindex
from .ads import Ads
from .auth import Auth
from .config import App, find_tvhconf, load_config
from .epg_archive import EpgArchive
from .favorites import Favorites
from .i18n import _
from .jobs import Jobs
from .cutter import Cutter
from .frames import Frames
from .learn import Learn
from .marks import Marks
from .posters import Posters
from .power import Power
from .previews import Previews
from .programme import Programme
from .seasons import Seasons
from .reception import Reception
from .server import make_handler
from .shift import Shift
from .teletext import TeletextService
from .timeshift import Timeshift
from .tvh_events import TvhEvents
from .updater import Updater


class DualStackServer(ThreadingHTTPServer):
    """Lauscht auf IPv6 und IPv4 zugleich – Handys nehmen für „raspi5.fritz.box“ oft die IPv6-Adresse."""
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server(bind, port, handler):
    if ':' in bind:  # IPv6-Adresse, z. B. „::“ = alle
        try:
            return DualStackServer((bind, port), handler)
        except OSError:
            if bind != '::':
                raise
            bind = '0.0.0.0'  # kein IPv6 auf diesem Rechner
    return ThreadingHTTPServer((bind, port), handler)


def main():
    # Sprache der Konsole aus der Umgebung (LANG=en_US.UTF-8 → en)
    i18n.set_default(i18n.pick('', os.environ.get('LANG', '').split('.')[0].replace('_', '-')))
    p = argparse.ArgumentParser(description=_('cli.description'))
    p.add_argument('--config', default=os.path.expanduser('~/.config/tvh-aufnahmen.json'), help=_('cli.config'))
    p.add_argument('--recdir', help=_('cli.recdir'))
    p.add_argument('--tvh', help=_('cli.tvh'))
    p.add_argument('--user', default=os.environ.get('TVH_USER'), help=_('cli.user'))
    p.add_argument('--password', default=os.environ.get('TVH_PASS'), help=_('cli.password'))
    p.add_argument('--lang', help=_('cli.lang'))
    p.add_argument('--tvhconf', help=_('cli.tvhconf'))
    p.add_argument('--tvh-service', default='tvheadend', help=_('cli.service'))
    p.add_argument('--port', type=int, default=8099, help=_('cli.port'))
    p.add_argument('--version', action='version', version='tvh-aufnahmen ' + __version__)
    p.add_argument('--bind', default='::', help=_('cli.bind'))
    a = p.parse_args()
    idle.end_orphans()

    default_dir = os.path.expanduser('~/Tvheadend/Extern/Aufnahmen')
    cfg = {'tvh': 'http://localhost:9981', 'lang': 'ger', 'user': '', 'password': '',
           'recdir': default_dir if os.path.isdir(default_dir) else '', 'tvhconf': find_tvhconf()}
    cfg.update(load_config(a.config))
    for k in App.KEYS:  # Startparameter haben Vorrang vor der Datei
        if getattr(a, k):
            cfg[k] = getattr(a, k)
    if cfg['recdir']:
        cfg['recdir'] = os.path.abspath(cfg['recdir'])
        if not os.path.isdir(cfg['recdir']):
            print(_('cli.warn_recdir', dir=cfg['recdir']))

    if cfg.get('tvhconf'):
        cfg['tvhconf'] = os.path.abspath(os.path.expanduser(cfg['tvhconf']))
    app = App(a.config, cfg, a.tvh_service)
    if cfg.get('ui_lang'):
        i18n.set_default(cfg['ui_lang'])  # zuletzt in der Oberfläche gewählt – für Benachrichtigungen
    app.posters = Posters(os.path.expanduser('~/.cache/tvh-aufnahmen/posters.json'),
                          client_id=lambda: app.cfg.get('trakt_id'))
    app.seasons = Seasons(client_id=lambda: app.cfg.get('trakt_id'))
    app.archive = EpgArchive()
    app.reception = Reception()
    app.previews = Previews(app)  # Vorschaubilder für die Zeitleiste
    app.ads = Ads(app)
    app.marks = Marks(app)
    app.programme = Programme(app)  # Beginn/Ende der Sendung aus dem Sendersignal
    app.programme.start()
    keyindex.IDLE = lambda: idle.busy(app.tvh)
    keyindex.INDEX = keyindex.KeyIndex()  # I-Bild-Verzeichnisse (Schnittmarken-Dialog, Schneiden)
    threading.Thread(target=keyindex.catch_up, args=(app,), daemon=True).start()
    app.learn = Learn(app)  # aus eigenen Schnittmarken lernen, je Sender
    app.frames = Frames(app)  # Standbilder des Schnittmarken-Dialogs: Zwischenspeicher, Vorausberechnung
    app.events = TvhEvents(app)
    app.events.on_dvr_change(lambda: setattr(app.ads, 'idle_since', 0))  # Werbeerkennung: neue Arbeit?
    app.cutter = Cutter(app)
    app.favorites = Favorites(app)
    app.events.on_epg_change(app.favorites.note_changes)  # Programmänderungen: nur Geändertes abgleichen
    app.events.on_epg_reset(app.favorites.note_reset)  # Meldungen evtl. verpasst: einmal komplett
    app.events.on_channel_change(app.favorites.note_channels)  # Senderlisten geändert: Favoriten nachführen
    app.teletext = TeletextService(lambda: app.tvh)
    app.updater = Updater(app)
    app.power = Power(app)  # Stromverbrauch (geschätzt), jede Minute im Jobs-Takt
    app.jobs = Jobs(app)
    app.timeshift = Timeshift(app)  # Anfang einer Sendung aus dem Timeshift-Puffer
    app.timeshift.start()
    app.shift = Shift(app)  # Zurückspulen im Live-Player
    app.auth = Auth(app)
    srv = make_server(a.bind, a.port, make_handler(app))
    print(_('cli.running', port=a.port, bind=a.bind))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


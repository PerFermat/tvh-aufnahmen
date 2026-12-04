"""Aktualisieren aus der Oberfläche: neue Version auf GitHub suchen und einspielen.

Kanal „release“ vergleicht die Versionsnummer mit dem neuesten Release, „dev“ den Stand (Commit) mit dem Zweig
main. Welcher Commit installiert ist, steht in build.json im Paket (schreiben install.sh und dieses Modul); fehlt
sie, gilt der Commit des Releases zur eigenen Versionsnummer. Eingespielt wird wie bei install.sh: Archiv laden,
prüfen, ob das neue Paket sich laden lässt, Programmordner tauschen (der alte bleibt als tvh_aufnahmen.alt
liegen), dann startet sich das Programm selbst neu (gleicher Prozess, gleiche Startparameter)."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

from . import __version__
from .i18n import _

REPO = 'PerFermat/tvh-aufnahmen'
API = 'https://api.github.com/repos/' + REPO
CHANNELS = ('release', 'dev', 'off')
CHECK_SECONDS = 6 * 3600  # GitHub erlaubt ohne Anmeldung 60 Anfragen je Stunde – alle 6 h reicht
PKG = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(PKG)  # Ordner mit tvh-aufnahmen.py
BUILD = os.path.join(PKG, 'build.json')


def _get(url, raw=False):
    req = urllib.request.Request(url, headers={'User-Agent': 'tvh-aufnahmen/' + __version__,
                                               'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return data if raw else json.loads(data)


def vtuple(v):
    """„v1.10.2“ → (1, 10, 2) – Versionen zahlenweise vergleichen, nicht als Text."""
    return tuple(int(x) for x in re.findall(r'\d+', v or ''))


def read_build():
    try:
        with open(BUILD) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class Updater:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.info = {}  # Ergebnis der letzten Prüfung
        self.checked = 0
        self.busy = False
        self.tag_sha = {}  # Release-Tag → Commit (für Installationen ohne build.json)

    @property
    def channel(self):
        c = self.app.cfg.get('update_channel')
        return c if c in CHANNELS else 'release'

    def blocker(self):
        """Grund, warum sich diese Installation nicht selbst aktualisieren kann – oder ''."""
        if os.path.isdir(os.path.join(BASE, '.git')):
            return _('srv.upd_git')
        if not os.path.isfile(os.path.join(BASE, 'tvh-aufnahmen.py')):
            return _('srv.upd_layout')
        if not (os.access(BASE, os.W_OK) and os.access(PKG, os.W_OK)):
            return _('srv.upd_rights', dir=BASE)
        return ''

    def installed_sha(self):
        sha = read_build().get('sha')
        if sha:
            return sha
        tag = 'v' + __version__
        if tag not in self.tag_sha:
            try:
                self.tag_sha[tag] = _get(API + '/commits/' + tag)['sha']
            except OSError:
                return ''
        return self.tag_sha[tag]

    def status(self):
        b = read_build()
        return dict(self.info, channel=self.channel, current=__version__, current_sha=(b.get('sha') or '')[:7],
                    checked=self.checked, busy=self.busy, blocker=self.blocker())

    def configure(self, channel):
        if channel not in CHANNELS:
            raise ValueError(_('srv.upd_channel'))
        self.app.change(update_channel=channel)
        self.info = {}
        return self.check() if channel != 'off' else self.status()

    def maybe_check(self):
        """Aus dem Hintergrund-Takt: höchstens alle CHECK_SECONDS bei GitHub nachsehen."""
        if self.channel != 'off' and time.time() - self.checked >= CHECK_SECONDS:
            self.check()

    def check(self):
        with self.lock:
            self.checked = time.time()
            try:
                self.info = self._check_release() if self.channel == 'release' else \
                    self._check_dev() if self.channel == 'dev' else {}
            except (OSError, ValueError, KeyError) as e:
                self.info = {'error': str(e)}
        return self.status()

    def _check_release(self):
        r = _get(API + '/releases/latest')
        tag = r['tag_name']
        return {'available': vtuple(tag) > vtuple(__version__), 'latest': tag.lstrip('v'), 'ref': tag,
                'title': r.get('name') or tag, 'notes': (r.get('body') or '')[:3000], 'url': r.get('html_url'),
                'date': r.get('published_at')}

    def _check_dev(self):
        head = _get(API + '/commits/main')
        sha = head['sha']
        have = self.installed_sha()
        commits, available = [], True
        if have == sha:
            available = False
        elif have:
            try:
                cmp = _get(API + '/compare/%s...%s' % (have, sha))
                available = cmp.get('status') in ('ahead', 'diverged')
                commits = [c['commit']['message'].split('\n')[0] for c in cmp.get('commits', [])][::-1][:30]
            except OSError:
                pass  # alter Stand auf GitHub nicht mehr bekannt (z. B. verschobenes Tag) – trotzdem anbieten
        try:
            init = _get('https://raw.githubusercontent.com/%s/%s/tvh_aufnahmen/__init__.py' % (REPO, sha),
                        raw=True).decode()
            version = re.search(r"__version__ = '([^']+)'", init).group(1)
        except (OSError, AttributeError):
            version = __version__
        return {'available': available, 'latest': '%s+%s' % (version, sha[:7]), 'ref': sha,
                'title': head['commit']['message'].split('\n')[0], 'commits': commits,
                'url': 'https://github.com/%s/commits/main' % REPO, 'date': head['commit']['committer']['date']}

    # ---------- Einspielen ----------
    def install(self, ref):
        """Stand ref (Release-Tag oder Commit aus der letzten Prüfung) laden, prüfen, tauschen, neu starten."""
        if not self.info.get('available') or ref != self.info.get('ref'):
            raise ValueError(_('srv.upd_stale'))
        why = self.blocker()
        if why:
            raise ValueError(why)
        with self.lock:
            if self.busy:
                raise ValueError(_('srv.upd_busy'))
            self.busy = True
        try:
            sha = ref if self.channel == 'dev' else _get(API + '/commits/' + ref)['sha']
            data = _get('https://github.com/%s/archive/%s.tar.gz' % (REPO, sha), raw=True)
            tmp = tempfile.mkdtemp(prefix='.update-', dir=BASE)  # gleiches Dateisystem → Umbenennen klappt
            try:
                src = self._unpack(data, tmp)
                with open(os.path.join(src, 'tvh_aufnahmen', 'build.json'), 'w') as f:
                    json.dump({'sha': sha, 'ref': ref, 'channel': self.channel, 'installed': int(time.time())}, f)
                # Lässt sich das neue Paket überhaupt laden? Sonst bleibt alles beim Alten.
                p = subprocess.run([sys.executable, '-c', 'import tvh_aufnahmen.cli'], cwd=src,
                                   capture_output=True, text=True, timeout=60)
                if p.returncode:
                    raise ValueError(_('srv.upd_broken', err=(p.stderr.strip().splitlines() or ['?'])[-1]))
                old = os.path.join(BASE, 'tvh_aufnahmen.alt')
                shutil.rmtree(old, ignore_errors=True)
                if os.path.exists(old):  # z. B. Dateien von root darin – dann eben daneben
                    old += '-%d' % time.time()
                os.rename(PKG, old)
                os.rename(os.path.join(src, 'tvh_aufnahmen'), PKG)
                for name in ('tvh-aufnahmen.py', 'install.sh'):
                    if os.path.isfile(os.path.join(src, name)):
                        shutil.copy2(os.path.join(src, name), os.path.join(BASE, name))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            self.busy = False
            raise
        print('Aktualisiert auf %s – starte neu' % ref)
        threading.Timer(1.5, self.restart).start()  # erst die Antwort an den Browser schicken
        return {'ok': True, 'version': self.info.get('latest')}

    @staticmethod
    def _unpack(data, dest):
        """Nur Programmdateien aus dem GitHub-Archiv auspacken, ohne Pfade außerhalb von dest und ohne Links."""
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            members = []
            for m in tar.getmembers():
                parts = m.name.split('/')
                if (m.name.startswith('/') or '..' in parts or len(parts) < 2 or not (m.isfile() or m.isdir())
                        or not (parts[1] in ('tvh-aufnahmen.py', 'install.sh') or parts[1] == 'tvh_aufnahmen')):
                    continue
                members.append(m)
            if hasattr(tarfile, 'data_filter'):  # neuere Python-Versionen: zusätzlich deren Schutz
                tar.extractall(dest, members=members, filter='data')
            else:
                tar.extractall(dest, members=members)
        tops = {m.name.split('/')[0] for m in members}
        src = os.path.join(dest, tops.pop()) if len(tops) == 1 else ''
        if not src or not os.path.isfile(os.path.join(src, 'tvh-aufnahmen.py')):
            raise ValueError(_('srv.upd_archive'))
        return src

    @staticmethod
    def restart():
        """Sich selbst mit denselben Startparametern neu starten (unter systemd bleibt es derselbe Dienst)."""
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable] + sys.argv)

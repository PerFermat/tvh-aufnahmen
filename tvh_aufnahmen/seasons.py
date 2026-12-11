"""Staffel und Folge einer Serienfolge bestimmen – für „Favorit nur ab Staffel …“ und die Anzeige „S03 E04“.

Das EPG nennt bei den meisten Sendern nur den deutschen Episodentitel („The Mentalist – Lügen und Kerzen“),
manche nicht einmal den, nur die Beschreibung. Trakt kennt die Folgen einer Serie meist mit deutschem Titel und
deutscher Inhaltsangabe; daraus wird je Serie eine Tabelle Episodentitel → (Staffel, Folge) gebaut, dazu die
Inhaltsangaben für den Vergleich mit der Beschreibung, und dauerhaft zwischengespeichert. Nachgeschlagen
wird nur, was gebraucht wird (Treffer der Favoriten, geöffnetes Detailfenster), im Hintergrund, eine Serie je
Sekunde; angezeigt wird überall, was schon bekannt ist. Steht die Staffel ausdrücklich im EPG („(S02/E07)“,
„Staffel 3, Folge 5“), gilt diese.
Ohne Trakt-Client-ID (Einstellungen) bleibt es bei diesen ausdrücklichen Angaben."""
import json
import os
import re
import threading
import time
import urllib.error

from .epg_archive import base_title, norm_title
from .posters import TraktKeyError, trakt_get

PATH = os.path.expanduser('~/.cache/tvh-aufnahmen/seasons.json')
REFRESH = 7 * 86400       # Episodenlisten wöchentlich neu (neue Staffeln, nachgetragene Übersetzungen)
REFRESH_MISS = 86400      # kommt ein unbekannter Episodentitel vor: höchstens täglich neu
VERSION = 3               # 2: Episodentitel auch ohne Artikel am Anfang, 3: Inhaltsangaben
OVERVIEW_CHARS = 400      # so viel der Inhaltsangabe wird gespeichert
DESC_MIN = 0.5            # Beschreibung passt, wenn die Hälfte ihrer Wörter in einer Inhaltsangabe steht …
DESC_MARGIN = 2           # … und doppelt so viele wie bei der nächstbesten Folge
CANDIDATES = 3            # so viele Suchtreffer bei Trakt probieren, bis die Episodentitel passen
# „Hauptstadtrevier (S02/E07)“, „S3 E5“, „Staffel 3, Folge 5“, „3. Staffel, Folge 5“
EXPLICIT = (re.compile(r'\bS(\d{1,2})\s*/?\s*E(\d{1,3})\b', re.I),
            re.compile(r'\bStaffel\s*(\d{1,2}),?\s*(?:Folge|Episode)\s*(\d{1,3})\b', re.I),
            re.compile(r'\b(\d{1,2})\.\s*Staffel,?\s*(?:Folge|Episode)\s*(\d{1,3})\b', re.I))
NUMBERED = re.compile(r'\(\s*\d{1,3}\s*/\s*\d{1,3}\s*\)')  # „(9/13)“: Folge 9 von 13 – ohne Staffel
GENRE_LINE = re.compile(r'^[^,]{2,40}, [^,]{1,30} (19|20)\d\d\b')  # „Komödie, USA 1962“ ist kein Episodentitel


def series_title(title):
    """Serientitel ohne Zusätze wie „(S02/E07)“, „(9/13)“, „(Wh.)“ oder „(1151)“ – normiert."""
    return norm_title(base_title(title))


def episode_name(e):
    """Episodentitel (erste Zeile des Untertitels) – oder '', wenn es keiner ist."""
    sub = (e.get('subtitle') or '').split('\n')[0].strip()
    if not sub or GENRE_LINE.match(sub) or norm_title(sub) == norm_title(e.get('title')):
        return ''
    return sub


def ep_keys(name):
    """Vergleichsformen eines Episodentitels: normiert und ohne Artikel am Anfang
    („Die Straße der Verdammten“ im EPG, „Straße der Verdammten“ bei Trakt)."""
    n = norm_title(name)
    short = re.sub(r'^(der|die|das|ein|eine|the|a|an) ', '', n)
    return [n, short] if short != n else [n]


def words(text):
    """Wörter ab 4 Buchstaben – für den Vergleich von EPG-Beschreibung und Inhaltsangabe."""
    return set(re.findall(r'\w{4,}', (text or '').lower()))


def by_description(overviews, desc):
    """(Staffel, Folge), deren Inhaltsangabe deutlich am besten zur Beschreibung passt – oder None.
    overviews: [(Staffel, Folge, Wortmenge)]. Maß: gemeinsame Wörter im Verhältnis zum kürzeren Text
    (die Beschreibung im EPG ist oft gekürzt)."""
    a = words(desc)
    if len(a) < 5:
        return None
    scores = sorted(((len(a & b) / min(len(a), len(b)), s, n) for s, n, b in overviews if len(b) >= 5),
                    reverse=True)
    if not scores or scores[0][0] < DESC_MIN or (len(scores) > 1 and scores[0][0] < DESC_MARGIN * scores[1][0]):
        return None
    return scores[0][1], scores[0][2]


def description(e):
    return e.get('description') or e.get('summary') or ''


def explicit(e):
    for rx in EXPLICIT:
        for k in ('title', 'subtitle'):
            m = rx.search(e.get(k) or '')
            if m:
                return int(m.group(1)), int(m.group(2))
    return None


def trakt_episodes(client_id, title, samples):
    """Serie bei Trakt suchen und ihre Folgen laden: {'slug', 'name', 'seasons', 'eps': {Titel: [S, F]},
    'ovs': [[S, F, Inhaltsangabe]]}. Unter den ersten Suchtreffern gilt der, dessen Episodentitel oder
    Inhaltsangaben zu samples passen (Paare Episodentitel, Beschreibung aus dem EPG)."""
    found = trakt_get(client_id, 'search/show', {'query': title, 'limit': 5}) or []
    want = {k for name, _d in samples if name for k in ep_keys(name)}
    first = None
    for hit in found[:CANDIDATES]:
        show = hit.get('show') or {}
        slug = (show.get('ids') or {}).get('slug')
        if not slug:
            continue
        eps, ovs, seasons = {}, [], 0
        for s in trakt_get(client_id, 'shows/%s/seasons' % slug, {'extended': 'episodes', 'translations': 'de'}) or []:
            if not s.get('number'):
                continue  # Staffel 0 = Specials
            seasons = max(seasons, s['number'])
            for ep in s.get('episodes') or []:
                de = [t for t in ep.get('translations') or [] if t.get('language') == 'de']
                names = [ep.get('title')] + [t.get('title') for t in de]
                ov = next((t['overview'] for t in de if t.get('overview')), '')
                if ov:
                    ovs.append([s['number'], ep.get('number'), ov[:OVERVIEW_CHARS]])
                for n in names:
                    for k in ep_keys(n or ''):
                        if k:
                            eps.setdefault(k, [s['number'], ep.get('number')])
        entry = {'slug': slug, 'name': show.get('title'), 'seasons': seasons, 'eps': eps, 'ovs': ovs, 'v': VERSION}
        ow = [(a, b, words(o)) for a, b, o in ovs]
        if want & set(eps) or any(by_description(ow, d) for _n, d in samples if d):
            return entry
        first = first or entry
        time.sleep(1)
    return first if not samples else None  # nichts passt – lieber keine als eine falsche Serie


class Seasons:
    def __init__(self, client_id=lambda: None, path=PATH):
        self.path = path
        self.client_id = client_id
        self.lock = threading.Lock()
        self.queue = {}    # Serientitel → [(Episodentitel, Beschreibung)] aus dem EPG (Stichprobe für die Suche)
        self.ov_words = {}  # Serientitel → [(Staffel, Folge, Wortmenge der Inhaltsangabe)], aus dem Zwischenspeicher
        self.urgent = []
        self.wake = threading.Event()
        self.version = 0   # steigt, wenn neue Angaben da sind (Favoriten rechnen dann neu)
        try:
            with open(path) as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            self.cache = {}
        threading.Thread(target=self.worker, daemon=True).start()

    def episode(self, e, want=False, urgent=False, deep=False):
        """(Staffel, Folge) einer Sendung oder None – über Episodentitel, sonst über die Beschreibung.
        want: unbekannte Serie zum Nachschlagen vormerken; Sendungen ohne Episodentitel (Filme, Nachrichten
        oder Serien, deren Sender keinen nennt) nur mit deep oder urgent – sonst würde jeder Film gesucht."""
        se = explicit(e)
        if se:
            return se
        name, desc = episode_name(e), description(e)
        key = series_title(e.get('title'))
        if not key or not (name or desc):
            return None
        with self.lock:
            hit = self.cache.get(key)
            eps = (hit or {}).get('eps') or {}
            se = next((eps[k] for k in ep_keys(name) if k in eps), None) if name else None
            if not se and desc and hit and hit.get('ovs'):
                if key not in self.ov_words:
                    self.ov_words[key] = [(a, b, words(o)) for a, b, o in hit['ovs']]
                se = by_description(self.ov_words[key], desc)
            # „Serie (9/13)“: nur zeigen, was Trakt schon kennt – für solche Titel keine eigene Suche
            numbered = bool(NUMBERED.search(e.get('title') or ''))
            if want and not numbered and self.client_id() and (name or deep or urgent):
                age = time.time() - (hit or {}).get('ts', 0)
                if not hit or age > REFRESH or (not se and (age > REFRESH_MISS or hit.get('v') != VERSION)):
                    self._enqueue(key, (name, desc[:OVERVIEW_CHARS]), urgent)
        return tuple(se) if se else None

    def looked_up(self, e):
        """Wurde die Serie dieser Sendung schon bei Trakt nachgeschlagen (gefunden oder nicht)?"""
        with self.lock:
            return bool(self.cache.get(series_title(e.get('title')), {}).get('ts'))

    def info(self, title):
        """Was Trakt über eine Serie weiß: {'name', 'seasons', 'slug'} – oder None (unbekannt/noch nicht gesucht)."""
        with self.lock:
            hit = self.cache.get(series_title(title))
        return hit and hit.get('slug') and {k: hit.get(k) for k in ('name', 'seasons', 'slug')}

    def pending(self, title):
        with self.lock:
            return series_title(title) in self.queue

    def _enqueue(self, key, sample, urgent):
        samples = self.queue.setdefault(key, [])
        if sample not in samples and len(samples) < 20:
            samples.append(sample)
        if urgent and key not in self.urgent:
            self.urgent.insert(0, key)
        self.wake.set()

    def attach(self, events, want=False):
        """Hängt „se“ = [Staffel, Folge] an Sendungen, deren Folge bekannt ist – außer der Titel nennt sie schon
        („Hauptstadtrevier (S02/E07)“)."""
        for e in events:
            se = self.episode(e, want)
            if se and not EXPLICIT[0].search(e.get('title') or ''):
                e['se'] = list(se)

    def detail(self, ev):
        """Detailfenster: Staffel/Folge eintragen, sofern das EPG keine nennt (dafür sofort nachschlagen)."""
        se = None if ev.get('seasonNumber') else self.episode(ev, want=True, urgent=True)
        if se:
            ev['seasonNumber'], ev['episodeNumber'] = se
        elif not ev.get('seasonNumber') and self.pending(ev.get('title')):
            ev['season_pending'] = True  # das Fenster fragt nach (status), bis Trakt geantwortet hat
        return ev

    def status(self, ev):
        """Für das offene Detailfenster: Staffel/Folge, sobald bekannt, und ob noch gesucht wird."""
        se = self.episode(ev) if ev else None
        return {'se': list(se) if se else None, 'pending': bool(ev) and not se and self.pending(ev.get('title'))}

    def worker(self):
        while True:
            self.wake.wait()
            with self.lock:
                key = (self.urgent.pop(0) if self.urgent else next(iter(self.queue), None))
                samples = self.queue.pop(key, []) if key else []
                if not self.queue:
                    self.urgent.clear()
                    self.wake.clear()
            cid = self.client_id()
            if not key or not cid:
                continue
            try:
                entry = trakt_episodes(cid, key, samples) or {}
            except TraktKeyError:
                time.sleep(3600)  # ungültige ID – nicht jede Serie einzeln abweisen lassen
                continue
            except urllib.error.HTTPError as e:
                time.sleep(60 if e.code == 429 else 10)
                continue
            except (OSError, ValueError):
                time.sleep(10)  # kein Internet o. Ä. – beim nächsten Bedarf neu
                continue
            with self.lock:
                entry['ts'], entry['v'] = int(time.time()), VERSION  # auch „nicht gefunden“ – sonst gleich wieder
                self.cache[key] = entry
                self.ov_words.pop(key, None)
                self.version += 1
                self.save()
            time.sleep(1)

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(self.cache, f, ensure_ascii=False)
        os.replace(tmp, self.path)

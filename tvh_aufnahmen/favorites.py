"""Favoriten: gespeicherte Stichwörter in frei anlegbaren Kategorien (Schauspieler, Filme, Serien …).

Jeder Favorit sucht sein Stichwort als ganzes Wort ohne Groß-/Kleinschreibung – nur im Titel oder auch in
Untertitel, Beschreibung, Mitwirkenden und Schlagwörtern – und filtert wie eine Serienaufnahme (Sender,
Senderliste, Wochentage, Startzeit, Dauer; siehe epg.event_filter). Gespeichert in der Konfiguration
(„favorites“), also auf dem Server für alle Geräte und mit in der Sicherung. Auf Wunsch meldet ntfy neue
Treffer eines Favoriten (check_new, stündlich). Mit „season_from“ zählen nur Folgen ab dieser Staffel (Staffel
und Folge aus seasons.py) – so meldet ein Favorit den Start einer neuen Staffel."""
import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta

from .epg import EVENT_FIELDS, episode_key, event_filter, planned_check, shorten, upcoming_entries
from . import __version__
from .i18n import _
from .seasons import episode_name, series_title
from .tvh import icon_url

CACHE_SECONDS = 3600  # Programmdaten ändern sich langsam; Neuabruf + Abgleich kostet ~0,3 s je Favorit (Pi 5)
# Abgleich-Takt (Einstellung fav_refresh): stündlich (CACHE_SECONDS) oder alle 6/12/24 h ab einer Uhrzeit – für
# EPG-Quellen, die nur einmal am Tag zu fester Zeit geladen werden (XMLTV): dann kurz danach abgleichen
REFRESH_HOURS = (1, 6, 12, 24)
# Meldet TVHeadend Programmänderungen (tvh_events, Klasse „epg“), werden nur die geänderten Sendungen nachgeladen
# und geprüft. Ändert sich ein großer Teil (z. B. XMLTV-Import), ist ein kompletter Neuabruf billiger.
FULL_RELOAD_SHARE, FULL_RELOAD_MIN = 0.2, 2000
LOAD_BATCH = 500  # so viele Sendungen je Abruf von epg/events/load
WARM_WHILE_USED = 1800  # Sekunden nach der letzten Nutzung (Programm, Suche, Favoriten) noch vorwärmen
TEXT_FIELDS = ('subtitle', 'summary', 'description')
FAV_KIND = 'tvh-aufnahmen-favorites'
COLOR = '#f59e0b'  # Kategorie ohne eigene Farbe
KEEP_FIELDS = EVENT_FIELDS + ('channelName', 'genre')
ITEM_KEYS = ('cat', 'term', 'regex', 'fulltext', 'channels', 'tag', 'weekdays', 'start', 'start_window', 'minduration',
             'maxduration', 'notify', 'season_from', 'exclude', 'record', 'record_dedup')
NO_MATCH_KEYS = ('season_from', 'notify', 'record', 'record_dedup')  # ändern die Treffer nicht
AUTO_MAX = 30  # mehr neue Treffer auf einmal: nicht automatisch aufnehmen (Favorit zu weit gefasst?), nur melden


def _text(value):
    """credits/keyword kommen je nach EPG-Quelle als Text, Liste oder Wörterbuch."""
    if isinstance(value, dict):
        return ' '.join(' '.join(map(str, v)) if isinstance(v, list) else str(k) for k, v in value.items())
    if isinstance(value, list):
        return ' '.join(map(str, value))
    return str(value or '')


def compile_term(item):
    """Suchmuster eines Favoriten: als ganzes Wort – oder mit „regex“ als regulärer Ausdruck, z. B. „^Cycling“
    (der Suchtext beginnt immer mit dem Titel, ^ heißt also Titelanfang). Groß-/Kleinschreibung egal."""
    term = item['term'].strip()
    if item.get('regex'):
        return re.compile(term, re.I)
    return re.compile(r'(?<!\w)' + re.escape(term) + r'(?!\w)', re.I)


def exclude_list(value):
    """Ausschluss-Begriffe als Liste (so gespeichert); ein einzelner Text gilt als ein Begriff – Kommas darin trennen
    nicht (sie können zu einem regulären Ausdruck gehören)."""
    if isinstance(value, list):
        return [str(p).strip() for p in value if str(p).strip()]
    return [str(value).strip()] if str(value or '').strip() else []


def compile_excludes(item, strict=False):
    """Ausschluss-Begriffe eines Favoriten, jeder wie der Suchtext: ganzes Wort oder – mit „regex“ – regulärer
    Ausdruck. strict: ungültiger Ausdruck → re.error (beim Speichern), sonst übergangen."""
    out = []
    for part in exclude_list(item.get('exclude')):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(compile_term({'term': part, 'regex': item.get('regex')}))
        except re.error:
            if strict:
                raise
    return out


class Favorites:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.events, self.chans, self.loaded = [], [], 0  # loaded: letzter kompletter Abruf (0 = steht an)
        self.ev = {}  # eventId → Sendung (dieselben Objekte wie in events)
        self.texts = {}  # eventId → (Titel, Volltext-Felder) – einmal je Sendung gebaut
        self.hit_sets = {}  # Favorit (Schlüssel) → eventIds der Treffer; schrittweise nachgeführt
        self.hit_items = {}  # Favorit (Schlüssel) → Favorit, für die Prüffunktion beim Nachführen
        self.by_id, self.by_id_src = {}, None  # eventId → Sendung zur Liste aus epg()
        self.used = 0  # letzte Nutzung durch die Oberfläche (siehe warm)
        self.plock = threading.Lock()  # für die gesammelten Meldungen (der Meldungs-Thread darf nicht warten)
        self.pending_changed, self.pending_deleted = set(), set()
        self.last_change, self.changed_n, self.pruned = 0, 0, time.time()
        self.chans_dirty = False  # Sender/Senderlisten in TVHeadend geändert (Meldung) – im nächsten Takt nachführen
        self.rec_due = False  # Favorit mit „automatisch aufnehmen“ gespeichert – im nächsten Takt planen

    # ---------- Daten ----------
    @property
    def data(self):
        d = self.app.cfg.get('favorites') or {}
        return {'cats': list(d.get('cats') or []), 'items': list(d.get('items') or [])}

    @staticmethod
    def color_of(d):
        """Favorit-ID → Farbe seiner Kategorie (fürs Programm: Streifen und Stern in dieser Farbe)."""
        cats = {c['id']: c.get('color') or COLOR for c in d['cats']}
        return {i['id']: cats.get(i.get('cat'), COLOR) for i in d['items']}

    def store(self, data):
        self.rec_due = self.rec_due or any(i.get('record') for i in data.get('items', []))
        self.app.change(favorites=data)

    @property
    def live(self):
        """Kommen Meldungen von TVHeadend an? Dann wird nur nach Änderungen abgeglichen, sonst im Takt."""
        events = getattr(self.app, 'events', None)
        return bool(events and events.alive)

    @staticmethod
    def slim(e):
        """Für Anzeige und Filter genügen wenige Felder; der Volltext steckt in texts (spart ~100 MB)."""
        return dict({k: e.get(k) for k in KEEP_FIELDS}, description=shorten(e.get('description'), 300))

    def epg(self):
        """Alle künftigen Sendungen und die Sender. Komplett neu geholt nur beim ersten Mal und im Rückfall
        (Neustart von TVHeadend, Meldungen verloren) – oder, solange keine Meldungen kommen, im eingestellten Takt."""
        with self.lock:
            if not self.loaded or (not self.live and time.time() >= self.next_refresh(self.loaded)):
                tvh = self.app.tvh
                now = time.time()
                with self.plock:  # was bis hierher gemeldet wurde, steckt gleich im Abruf; Späteres bleibt gemerkt
                    self.pending_changed, self.pending_deleted = set(), set()
                raw = [e for e in tvh.call('epg/events/grid', limit=100000).get('entries', [])
                       if e.get('stop', 0) > now]
                self.chans = tvh.call('channel/grid', limit=100000, all=1).get('entries', [])
                self.texts = {e['eventId']: self.text_of(e) for e in raw}
                self.ev = {e['eventId']: self.slim(e) for e in raw}
                self.events = list(self.ev.values())
                self.hit_sets, self.hit_items = {}, {}
                self.loaded = time.time()
                print('Favoriten: Programm komplett geladen (%d Sendungen, %.1f s)' % (len(raw), self.loaded - now),
                      flush=True)
            return self.events, self.chans

    # ---------- Meldungen von TVHeadend (tvh_events) ----------
    def note_changes(self, changed, deleted):
        """Vom Meldungs-Thread: nur merken – abgeglichen wird im Minutentakt (apply_pending)."""
        with self.plock:
            self.pending_changed |= set(changed)
            self.pending_changed -= set(deleted)
            self.pending_deleted |= set(deleted)

    def note_reset(self):
        """Neues Postfach bei TVHeadend: Meldungen können gefehlt haben – beim nächsten Mal komplett neu."""
        self.loaded = 0

    def note_channels(self):
        """Meldung von TVHeadend: Sender oder Senderlisten geändert (auch in TVHeadend selbst oder in Kodi)."""
        self.chans_dirty = True

    def channels_changed(self):
        """Sender und Senderlisten neu holen; Favoriten mit Senderliste werden beim nächsten Mal neu ermittelt –
        welche Sender zur Liste gehören, steckt nicht im Schlüssel der Treffer. True, wenn etwas zu tun war."""
        self.chans_dirty = False
        if not self.loaded:
            return False  # der nächste komplette Abruf holt die Sender ohnehin
        chans = self.app.tvh.call('channel/grid', limit=100000, all=1).get('entries', [])
        with self.lock:
            self.chans = chans
            for key in [k for k in self.hit_sets if dict(k).get('tag') not in ('', 'None')]:
                self.hit_sets.pop(key, None)
                self.hit_items.pop(key, None)
        return True

    def apply_pending(self):
        """Gemeldete Änderungen einarbeiten: geänderte Sendungen nachladen und nur diese gegen die Favoriten prüfen.
        True, wenn ein Favorit mit Benachrichtigung dabei neue Treffer bekommen hat (→ ntfy-Prüfung)."""
        relisted = self.chans_dirty and self.channels_changed()
        with self.plock:
            changed, deleted = self.pending_changed, self.pending_deleted
            self.pending_changed, self.pending_deleted = set(), set()
        if not (changed or deleted) or not self.loaded:
            return relisted  # nichts zu tun – oder ein kompletter Abruf steht ohnehin an
        if len(changed) > max(FULL_RELOAD_MIN, FULL_RELOAD_SHARE * len(self.ev)):
            print('Favoriten: %d Sendungen geändert – kompletter Abgleich' % len(changed), flush=True)
            self.loaded = 0
            self.warm(force=True)
            return False  # der neue Abruf (loaded) löst die ntfy-Prüfung aus
        t0 = time.time()
        got = {}
        ids = sorted(changed)
        for i in range(0, len(ids), LOAD_BATCH):
            for e in self.app.tvh.call('epg/events/load', eventId=json.dumps(ids[i:i + LOAD_BATCH])).get('entries', []):
                got[e.get('eventId')] = e
        now, notify = time.time(), False
        current = {self.item_key(it) for it in self.data['items']}
        with self.lock:
            for key in [k for k in self.hit_sets if k not in current]:  # geänderte/gelöschte Favoriten
                self.hit_sets.pop(key, None)
                self.hit_items.pop(key, None)
            fresh = {i: e for i, e in got.items() if i in changed and e.get('stop', 0) > now}
            gone = deleted | (changed - set(fresh))
            for i in gone:
                self.ev.pop(i, None)
                self.texts.pop(i, None)
            for i, e in fresh.items():
                self.texts[i] = self.text_of(e)
                self.ev[i] = self.slim(e)
            for key, hits in self.hit_sets.items():
                it = self.hit_items[key]
                m = self.matcher(it, self.chans, self.texts)
                hits -= gone
                for i, e in fresh.items():
                    if m(self.ev[i]):
                        notify = notify or (i not in hits and bool(it.get('notify') or it.get('record')))
                        hits.add(i)
                    else:
                        hits.discard(i)
            self.events = list(self.ev.values())
            self.last_change, self.changed_n = time.time(), self.changed_n + len(changed) + len(deleted)
        print('Favoriten: %d geändert, %d gelöscht abgeglichen (%.2f s)' % (len(fresh), len(gone), time.time() - t0),
              flush=True)
        return notify or relisted

    # ---------- Takt ----------
    def refresh_cfg(self):
        """(Stunden, Uhrzeit in Minuten nach Mitternacht) – Uhrzeit nur bei mehr als einer Stunde."""
        r = self.app.cfg.get('fav_refresh') or {}
        hours = r.get('hours') if r.get('hours') in REFRESH_HOURS else 1
        return hours, int(r.get('at') or 0) % 1440

    def next_refresh(self, after):
        """Nächster Neuabruf nach dem Zeitpunkt after: stündlich bzw. zur nächsten Uhrzeit at, at+h, … (Ortszeit –
        über datetime gerechnet, damit Sommer-/Winterzeit stimmen)."""
        hours, at = self.refresh_cfg()
        if hours == 1:
            return after + CACHE_SECONDS
        times = sorted({(at + k * hours * 60) % 1440 for k in range(24 // hours)})
        day = datetime.fromtimestamp(after).replace(hour=0, minute=0, second=0, microsecond=0)
        for d in range(3):
            base = day + timedelta(days=d)
            for m in times:
                t = base.replace(hour=m // 60, minute=m % 60).timestamp()
                if t > after:
                    return t
        return after + hours * 3600  # nicht erreichbar

    def refresh_info(self):
        hours, at = self.refresh_cfg()
        live = self.live
        return {'hours': hours, 'at': at, 'choices': REFRESH_HOURS, 'last': int(self.loaded) or None,
                'next': int(self.next_refresh(self.loaded or time.time())) if hours > 1 and not live else None,
                'live': live, 'last_change': int(self.last_change) or None, 'changed_n': self.changed_n}

    def configure(self, req):
        hours = int(req.get('hours') or 1)
        if hours not in REFRESH_HOURS:
            raise ValueError('hours')
        self.app.change(fav_refresh={'hours': hours, 'at': int(req.get('at') or 0) % 1440})
        with self.lock:
            self.loaded = 0  # neuer Takt gilt ab sofort (bei 6–24 h lädt warm gleich neu)
        return self.refresh_info()

    def warm(self, force=False):
        """Im Hintergrund (jede Minute aufgerufen): Programmdaten und Treffer neu aufbauen, bevor eine Seite
        darauf warten müsste. Mit Meldungen von TVHeadend: nur wenn ein kompletter Abruf ansteht (Start, Rückfall).
        Sonst stündlich: kurz vor Ablauf, aber nur solange jemand die Oberfläche nutzt (sonst lädt das stündlich das
        ganze EPG – unnötige Last; die ntfy-Prüfung holt es sich selbst). Alle 6–24 h: immer zur eingestellten
        Uhrzeit (und nach einem Neustart) – selten genug, und danach wartet niemand."""
        items = self.data['items']
        if not items:
            return
        hours, _at = self.refresh_cfg()
        now = time.time()
        if now - self.pruned > 3600:  # Vergangenes aus dem Bestand (bei Meldungen wird ja nicht mehr neu geladen)
            self.pruned = now
            with self.lock:
                old = [i for i, e in self.ev.items() if (e.get('stop') or 0) <= now]
                for i in old:
                    self.ev.pop(i, None)
                    self.texts.pop(i, None)
                if old:
                    self.events = list(self.ev.values())
                    for hits in self.hit_sets.values():
                        hits.difference_update(old)
        if force:
            pass
        elif self.live:
            if self.loaded:
                return
        elif hours == 1:
            if now < self.next_refresh(self.loaded) - 90 or now - self.used > WARM_WHILE_USED:
                return
        elif self.loaded and now < self.next_refresh(self.loaded):
            return
        with self.lock:
            self.loaded = 0
        for it in items:
            self.matches(it)

    @staticmethod
    def text_of(e):
        """Suchtexte einer Sendung: nur Titel und Volltext (Untertitel, Beschreibung, Mitwirkende, Schlagwörter)."""
        title = e.get('title') or ''
        # einzeln (nicht zusammengehängt): ^ und $ gelten dann je Feld – „Serie$“ trifft auch im Volltext den Titel
        full = tuple(x for x in [title] + [e.get(k) or '' for k in TEXT_FIELDS]
                     + [_text(e.get('credits')), _text(e.get('keyword'))] if x)
        return title, full

    # ---------- Treffer ----------
    def matcher(self, item, chans, texts=None):
        """Prüffunktion für einen Favoriten. texts: vorberechnete Suchtexte je eventId (siehe text_of)."""
        try:
            rx = compile_term(item)
        except re.error:  # ungültiger Ausdruck (sollte beim Speichern schon abgelehnt sein) – trifft nichts
            return lambda e: False
        ok = event_filter(item, chans)
        full = item.get('fulltext', True)
        excl = compile_excludes(item)  # z. B. Schauspieler-Favorit ohne bestimmte Serien

        def match(e):
            t = (texts or {}).get(e.get('eventId')) or self.text_of(e)
            fields = t[1] if full else (t[0],)
            return (any(rx.search(x) for x in fields) and not any(x.search(f) for x in excl for f in fields)
                    and ok(e))
        return match

    @staticmethod
    def item_key(item):
        return tuple((k, str(item.get(k))) for k in ITEM_KEYS if k not in NO_MATCH_KEYS)

    def matches(self, item):
        """Künftige Sendungen, die ein Favorit trifft – einmal über alle Sendungen ermittelt (kostet gut 0,3 s je
        Favorit), danach mit den Meldungen von TVHeadend nachgeführt (apply_pending), bis komplett neu geladen wird
        oder sich der Favorit ändert."""
        events, chans = self.epg()
        key = self.item_key(item)
        with self.lock:
            if self.by_id_src is not events:
                self.by_id, self.by_id_src = {e['eventId']: e for e in events}, events
            ids = self.hit_sets.get(key)
            if ids is None:
                m = self.matcher(item, chans, self.texts)
                ids = self.hit_sets[key] = {e['eventId'] for e in events if m(e)}
                self.hit_items[key] = dict(item)
            now = time.time()  # die Daten können bis zu einem Tag alt sein – Vergangenes weglassen
            hit = sorted((self.by_id[i] for i in ids if i in self.by_id and self.by_id[i].get('stop', 0) > now),
                         key=lambda e: (e.get('start') or 0, e['eventId']))
        first = int(item.get('season_from') or 0)
        seasons = getattr(self.app, 'seasons', None)
        if not first or not seasons:
            return hit
        # nur Folgen ab Staffel „first“. Folgen mit unbekannter Staffel zählen mit, sobald die Serie bei Trakt
        # nachgeschlagen ist: Gerade neue Staffeln haben dort oft noch keine deutschen Titel – lieber eine
        # Meldung „Staffel unbekannt“ zu viel als einen Staffelstart verpassen
        out = []
        for e in hit:
            se = seasons.episode(e, want=True, deep=True)
            if se[0] >= first if se else seasons.looked_up(e):
                out.append(e)
        return out

    def season_hint(self, req):
        """Für das Formular: welche Staffeln die Treffer eines (noch nicht gespeicherten) Favoriten im Programm
        haben und wie viele Staffeln die Serie laut Trakt hat – je Serie."""
        seasons = getattr(self.app, 'seasons', None)
        item = {k: req.get(k) for k in ITEM_KEYS if k != 'season_from'}
        item['term'] = (item.get('term') or '').strip()
        if not seasons or len(item['term']) < 2:
            return {'series': [], 'trakt': bool(seasons and seasons.client_id())}
        try:
            compile_term(item)
        except re.error:
            return {'series': [], 'trakt': bool(seasons.client_id())}
        item['fulltext'] = item.get('fulltext') is not False
        series = {}
        for e in self.matches(item):
            se = seasons.episode(e, want=True, urgent=True)
            key = series_title(e.get('title'))
            if not episode_name(e) and not se and not seasons.info(e.get('title')):
                continue  # Film, Nachrichten … – keine Serienfolge (Trakt kennt keine Serie dieses Namens)
            s = series.setdefault(key, {'title': e.get('title'), 'seasons': set(), 'unknown': 0})
            if se:
                s['seasons'].add(se[0])
            else:
                s['unknown'] += 1
        out = []
        for key, s in sorted(series.items(), key=lambda x: -len(x[1]['seasons']) - x[1]['unknown'])[:8]:
            out.append({'title': s['title'], 'seasons': sorted(s['seasons']), 'unknown': s['unknown'],
                        'trakt': seasons.info(s['title']), 'pending': seasons.pending(s['title'])})
        return {'series': out, 'trakt': bool(seasons.client_id())}

    def overview(self):
        self.used = time.time()
        return self._overview()

    def _overview(self):
        """Kategorien und Favoriten mit Trefferzahl; je Kategorie die Sendungen aller ihrer Stichwörter
        zusammen – eine Sendung, die mehrere trifft, zählt einmal (wie in der Liste „Alle“)."""
        d = self.data
        found = {}
        for it in d['items']:
            hits = self.matches(it)
            it['count'] = len(hits)
            found.setdefault(it.get('cat'), set()).update(e['eventId'] for e in hits)
        for c in d['cats']:
            c['count'] = len(found.get(c['id'], ()))
        return d

    def hits(self, item_id=None, cat_id=None):
        """Treffer eines Favoriten – oder mit cat_id aller Favoriten einer Kategorie zusammen; jede Sendung
        trägt dann in „fav“ die Stichwörter, die sie treffen."""
        self.used = time.time()
        d = self.data
        if cat_id:
            cat = next((c for c in d['cats'] if c['id'] == cat_id), None)
            if not cat:
                raise ValueError(_('srv.fav_not_found'))
            items, item = [i for i in d['items'] if i.get('cat') == cat_id], {'id': cat_id, 'cat': cat, 'all': True}
        else:
            item = next((i for i in d['items'] if i['id'] == item_id), None)
            if not item:
                raise ValueError(_('srv.fav_not_found'))
            items = [item]
        found, color, unknown = {}, self.color_of(d), set()
        seasons = getattr(self.app, 'seasons', None)
        for it in items:
            for e in self.matches(it):
                found.setdefault(e['eventId'], (e, [], color[it['id']]))[1].append(it['term'])
                if it.get('season_from') and not seasons.episode(e):
                    unknown.add(e['eventId'])  # zählt mit, Staffel aber unbekannt (siehe matches)
        is_planned = planned_check(self.app.tvh)
        icons = {c['uuid']: icon_url(c) for c in self.epg()[1]}
        out = []
        for e, terms, favc in sorted(found.values(), key=lambda x: x[0]['start']):
            ev = {k: e.get(k) for k in EVENT_FIELDS + ('channelName',)}
            ev['icon'] = icons.get(e.get('channelUuid'), '')
            if cat_id:
                ev['fav'], ev['favc'] = terms, favc
            ev['description'] = shorten(ev.get('description'), 300)
            ev['planned'] = is_planned(e)
            if e['eventId'] in unknown:
                ev['se_unknown'] = True
            out.append(ev)
        if seasons:
            seasons.attach(out, want=True)
        return {'item': item, 'events': out}

    def marked(self, res):
        """Antwort von epg_day/epg_search mit Markierung (und, soweit bekannt, Staffel/Folge) zurückgeben."""
        self.used = time.time()
        self.marks(res['events'])
        if getattr(self.app, 'seasons', None):
            self.app.seasons.attach(res['events'])
        return res

    def marks(self, events):
        """Hängt an Sendungen (Programm, Suche) „fav“ an: die Stichwörter der Favoriten, die sie treffen."""
        d = self.data
        items, color = d['items'], self.color_of(d)
        if not items:
            return
        cached, chans = self.epg()
        known = {e['eventId'] for e in cached}
        by_id = {}  # eventId → [(Stichwort, Farbe)]
        for it in items:
            for e in self.matches(it):
                by_id.setdefault(e['eventId'], []).append((it['term'], color[it['id']]))
        one = {}  # Suchtext der gerade geprüften Sendung – je Sendung nur einmal gebaut, für alle Favoriten
        ms = [(it['term'], color[it['id']], self.matcher(it, chans, one)) for it in items]
        for e in events:
            if e.get('eventId') in known and not e.get('archived'):
                hit = by_id.get(e['eventId'])
            else:  # vorbei oder aus dem Archiv – direkt prüfen
                one.clear()
                one[e.get('eventId')] = self.text_of(e)
                hit = [(t, c) for t, c, m in ms if e.get('start') and e.get('stop') and m(e)]
            if hit:
                e['fav'] = [t for t, _c in hit]
                e['favc'] = hit[0][1]  # trifft sie mehrere Kategorien, zählt die des ersten Favoriten

    # ---------- Ändern ----------
    def save_cat(self, req):
        name = (req.get('name') or '').strip()
        if not name or len(name) > 40:
            raise ValueError(_('srv.fav_cat_name'))
        d = self.data
        if any(c['name'].lower() == name.lower() and c['id'] != req.get('id') for c in d['cats']):
            raise ValueError(_('srv.fav_cat_exists', name=name))
        cat = next((c for c in d['cats'] if c['id'] == req.get('id')), None)
        if cat:
            cat['name'] = name
        else:
            cat = {'id': secrets.token_hex(6), 'name': name}
            d['cats'].append(cat)
        self.store(d)
        return dict(self.overview(), saved=cat['id'])

    def cat_color(self, cat_id, color):
        """Farbe einer Kategorie setzen; leer = Standardfarbe."""
        color = (color or '').lower()
        if color and not re.fullmatch(r'#[0-9a-f]{6}', color):
            raise ValueError(_('srv.fav_color'))
        d = self.data
        cat = next((c for c in d['cats'] if c['id'] == cat_id), None)
        if not cat:
            raise ValueError(_('srv.fav_not_found'))
        if color and color != COLOR:
            cat['color'] = color
        else:
            cat.pop('color', None)
        self.store(d)
        return self.overview()

    def delete_cat(self, cat_id):
        d = self.data
        d['cats'] = [c for c in d['cats'] if c['id'] != cat_id]
        d['items'] = [i for i in d['items'] if i.get('cat') != cat_id]
        self.store(d)
        return self.overview()

    @staticmethod
    def clean_fields(f, cats):
        """Filterfelder eines Favoriten prüfen und vereinheitlichen – nur die Schlüssel, die f enthält
        (Einzelformular: alle, Sammelbearbeitung: die angehakten)."""
        out = dict(f)
        if 'cat' in f and not any(c['id'] == f['cat'] for c in cats):
            raise ValueError(_('srv.fav_cat_missing'))
        if 'fulltext' in f:
            out['fulltext'] = f['fulltext'] is not False
        if 'exclude' in f:  # einzeln eingegeben, als Liste gespeichert (Kommas im Ausdruck sind kein Problem)
            out['exclude'] = list(dict.fromkeys(p[:200] for p in exclude_list(f['exclude'])))[:30]
        for k in ('notify', 'record', 'record_dedup'):
            if k in f:
                out[k] = bool(f[k])
        if 'season_from' in f:
            out['season_from'] = min(99, max(0, int(f['season_from'] or 0)))
        if 'channels' in f:
            out['channels'] = [c for c in f['channels'] or [] if isinstance(c, str)]
        if 'tag' in f:
            out['tag'] = f['tag'] if isinstance(f['tag'], str) else ''
        if 'weekdays' in f:
            out['weekdays'] = sorted({int(w) for w in f['weekdays'] or [] if 1 <= int(w) <= 7}) or list(range(1, 8))
        for k in ('minduration', 'maxduration'):
            if k in f:
                out[k] = max(0, int(f[k] or 0))
        for k in ('start', 'start_window'):
            if k in f:
                out[k] = f[k] if re.fullmatch(r'\d{1,2}:\d{2}', str(f[k] or '')) else ''
        return out

    def save_item(self, req):
        d = self.data
        item = {k: req.get(k) for k in ITEM_KEYS}
        item['term'] = (item['term'] or '').strip()
        item['regex'] = bool(item['regex'])
        if len(item['term']) < 2 or len(item['term']) > (200 if item['regex'] else 80):
            raise ValueError(_('srv.fav_term'))
        item = self.clean_fields(item, d['cats'])
        try:
            compile_term(item)
            compile_excludes(item, strict=True)
        except re.error as e:
            raise ValueError(_('srv.fav_regex', err=e)) from None
        old = next((i for i in d['items'] if i['id'] == req.get('id')), None)
        if old:
            old.update(item)
            item = old
        else:
            item['id'] = secrets.token_hex(6)
            d['items'].append(item)
        self.store(d)
        return dict(self.overview(), saved=item['id'])

    def bulk_update(self, ids, fields):
        """Sammelbearbeitung: dieselben Filterwerte in mehrere Favoriten schreiben. Nur die übergebenen Felder
        ändern sich; Stichwort und Regex bleiben je Favorit. Senderwahl immer als Paar (Liste oder Auswahl)."""
        d = self.data
        f = {k: v for k, v in (fields or {}).items() if k in ITEM_KEYS and k not in ('term', 'regex')}
        if 'channels' in f or 'tag' in f:
            f.setdefault('channels', [])
            f.setdefault('tag', '')
        f = self.clean_fields(f, d['cats'])
        ids = set(ids or [])
        for it in d['items']:  # Ausschluss als Regex: je Favorit prüfen (Regex-Modus ist je Favorit verschieden)
            if it['id'] in ids and 'exclude' in f:
                try:
                    compile_excludes(dict(it, exclude=f['exclude']), strict=True)
                except re.error as e:
                    raise ValueError(_('srv.fav_regex', err=e)) from None
        n = 0
        for it in d['items']:
            if it['id'] in ids:
                it.update(f)
                n += 1
        if n:
            self.store(d)
        return dict(self.overview(), changed=n)

    def bulk_delete(self, ids):
        d = self.data
        ids = set(ids or [])
        d['items'] = [i for i in d['items'] if i['id'] not in ids]
        self.store(d)
        return self.overview()

    def delete_item(self, item_id):
        d = self.data
        d['items'] = [i for i in d['items'] if i['id'] != item_id]
        self.store(d)
        return self.overview()

    # ---------- Export/Import ----------
    def tag_names(self):
        tags = self.app.tvh.call('channeltag/grid', limit=1000, all=1).get('entries', [])
        return {t['uuid']: t.get('name') or '' for t in tags}

    def export(self):
        """Favoriten als Datei: Kategorien und Favoriten; Sender und Senderliste zusätzlich mit Namen, damit ein
        anderer Server (andere Kennungen) sie zuordnen kann."""
        d = self.data
        chans = {c['uuid']: c.get('name') or '' for c in self.epg()[1]}
        tags = self.tag_names()
        items = []
        for it in d['items']:
            x = {k: it.get(k) for k in ('id',) + ITEM_KEYS if it.get(k) not in (None, '')}
            if it.get('channels'):
                x['channel_names'] = [chans.get(u, '') for u in it['channels']]
            if it.get('tag'):
                x['tag_name'] = tags.get(it['tag'], '')
            items.append(x)
        return {'kind': FAV_KIND, 'version': __version__, 'created': time.strftime('%Y-%m-%d %H:%M'),
                'cats': [{k: c[k] for k in ('id', 'name', 'color') if c.get(k)} for c in d['cats']], 'items': items}

    def import_data(self, data, mode):
        """Favoriten aus einer Exportdatei übernehmen. mode „merge“: zu den vorhandenen dazu (Kategorien nach
        Namen zusammengeführt, gleiche Stichwörter in derselben Kategorie übersprungen); „replace“: ersetzen.
        Sender und Senderlisten: erst nach Kennung, sonst nach Namen; was es hier nicht gibt, entfällt."""
        if not isinstance(data, dict) or data.get('kind') != FAV_KIND or not isinstance(data.get('cats'), list) \
                or not isinstance(data.get('items'), list):
            raise ValueError(_('srv.fav_import_bad'))
        d = self.data if mode != 'replace' else {'cats': [], 'items': []}
        chans = self.epg()[1]
        ch_ids = {c['uuid'] for c in chans}
        ch_by_name = {(c.get('name') or '').lower(): c['uuid'] for c in chans}
        tags = self.tag_names()
        tag_by_name = {n.lower(): u for u, n in tags.items()}
        cat_by_name = {c['name'].lower(): c for c in d['cats']}
        cat_map, added, skipped, lost = {}, 0, 0, 0
        for c in data['cats']:
            name = str((c or {}).get('name') or '').strip()[:40]
            if not name:
                continue
            cat = cat_by_name.get(name.lower())
            if not cat:
                cat = {'id': secrets.token_hex(6), 'name': name}
                if re.fullmatch(r'#[0-9a-f]{6}', str(c.get('color') or '')):
                    cat['color'] = c['color']
                d['cats'].append(cat)
                cat_by_name[name.lower()] = cat
            cat_map[c.get('id')] = cat['id']
        have = {(i.get('cat'), i['term'].lower(), bool(i.get('regex'))) for i in d['items']}
        for raw in data['items']:
            if not isinstance(raw, dict) or raw.get('cat') not in cat_map:
                skipped += 1
                continue
            item = {k: raw.get(k) for k in ITEM_KEYS}
            item['cat'] = cat_map[raw['cat']]
            item['term'] = str(item['term'] or '').strip()
            item['regex'] = bool(item['regex'])
            try:
                if not 2 <= len(item['term']) <= (200 if item['regex'] else 80):
                    raise ValueError
                compile_term(item)
                names = raw.get('channel_names') or []
                chs = []
                for n, u in enumerate(item['channels'] or []):
                    u = u if u in ch_ids else ch_by_name.get(str(names[n] if n < len(names) else '').lower())
                    if u:
                        chs.append(u)
                lost += len(item['channels'] or []) - len(chs)
                item['channels'] = chs
                if item['tag'] and item['tag'] not in tags:
                    item['tag'] = tag_by_name.get(str(raw.get('tag_name') or '').lower(), '')
                    lost += not item['tag']
                item = self.clean_fields(item, d['cats'])
            except (ValueError, TypeError, re.error):
                skipped += 1
                continue
            key = (item['cat'], item['term'].lower(), item['regex'])
            if key in have:
                skipped += 1
                continue
            have.add(key)
            item['id'] = secrets.token_hex(6)
            d['items'].append(item)
            added += 1
        self.store(d)
        return dict(self.overview(), added=added, skipped=skipped, lost=lost)

    # ---------- ntfy ----------
    @staticmethod
    def seen_id(item):
        return item['id'] + (':S%d' % item['season_from'] if item.get('season_from') else '')

    def check_new(self, jobs):
        """Neue Treffer der Favoriten mit „notify“ melden. Gesehene Sendungen merkt sich der Job-Zustand;
        beim ersten Lauf eines Favoriten wird nur gemerkt, damit nicht alles Vorhandene als neu gilt."""
        items = [i for i in self.data['items'] if i.get('notify')]
        seen = jobs.state.setdefault('fav_seen', {})
        changed = False
        for it in items:
            hits = self.matches(it)
            ids = {str(e['eventId']) for e in hits}
            sid = self.seen_id(it)  # neue Staffelgrenze = neu anfangen, sonst gälte alles dazwischen als neu
            first = sid not in seen
            known = set(seen.get(sid, []))
            fresh = [e for e in sorted(hits, key=lambda e: e['start']) if str(e['eventId']) not in known]
            if fresh and not first:
                se = {e['eventId']: self.app.seasons.episode(e) for e in fresh} if it.get('season_from') else {}
                lines = ['%s %s%s · %s' % (time.strftime('%d.%m. %H:%M', time.localtime(e['start'])),
                                           e.get('title') or '',
                                           (' S%02dE%02d' % se[e['eventId']] if se[e['eventId']] else ' S?')
                                           if se else '', e.get('channelName') or '') for e in fresh[:5]]
                if len(fresh) > 5:
                    lines.append(_('srv.fav_n_more', n=len(fresh) - 5))
                nums = [s[0] for s in se.values() if s]
                if nums:
                    title = _('srv.fav_season_title', term=it['term'], season=min(nums), n=len(fresh))
                elif se:
                    title = _('srv.fav_season_unknown', term=it['term'], n=len(fresh))
                else:
                    title = _('srv.fav_n_title', term=it['term'], n=len(fresh))
                jobs.notify(title, '\n'.join(lines), 'star', 3, click='#fav')
            if first or fresh or known - ids:
                seen[sid] = sorted(ids | (known & ids))
                changed = True
        for k in list(seen):  # gelöschte Favoriten, ntfy wieder aus oder andere Staffelgrenze
            if k not in {self.seen_id(i) for i in items}:
                del seen[k]
                changed = True
        if changed:
            jobs.save_state()

    # ---------- automatisch aufnehmen ----------
    @staticmethod
    def rec_key(e):
        """Sendung unabhängig von der eventId (die vergibt TVHeadend nach einem Neustart neu): Sender und Start."""
        return '%s@%d' % (e.get('channelUuid') or e.get('channel'), int(e.get('start') or 0))

    def auto_record(self, jobs):
        """Treffer der Favoriten mit „record“ zur Aufnahme planen – wie eine Serienaufnahme, aber mit den Filtern der
        Favoriten (Ausschluss, regulärer Ausdruck je Feld …). Jede Sendung wird einmal behandelt (Job-Zustand
        „fav_rec“): löscht man eine so geplante Aufnahme, kommt sie nicht wieder. „record_dedup“: keine
        Wiederholungen – Titel und Folge (Untertitel) schon geplant oder aufgenommen, bzw. ohne Folge der Titel."""
        self.rec_due = False
        items = [i for i in self.data['items'] if i.get('record')]
        done = jobs.state.setdefault('fav_rec', {})
        now = time.time()
        changed = False
        for k in list(done):  # gelöschte Favoriten bzw. „aufnehmen“ aus; Vergangenes vergessen
            keep = [x for x in done[k] if int(x.rsplit('@', 1)[1]) > now - 86400]
            if k not in {i['id'] for i in items}:
                del done[k]
                changed = True
            elif len(keep) != len(done[k]):
                done[k] = keep
                changed = True
        warned = jobs.state.setdefault('fav_rec_warn', {})
        if not items:
            if changed:
                jobs.save_state()
            return
        tvh = self.app.tvh
        planned = upcoming_entries(tvh)  # auch übersprungene: die hat jemand bewusst abgeschaltet
        by_event = {p.get('broadcast') for p in planned if p.get('broadcast')}
        by_time = {self.rec_key(p) for p in planned}
        eps = None
        for it in items:
            handled = set(done.get(it['id'], []))
            new = [e for e in self.matches(it) if e.get('start', 0) > now and self.rec_key(e) not in handled]
            todo, skip = [], []
            if it.get('record_dedup') and eps is None:
                eps = {episode_key(p.get('disp_title'), p.get('disp_subtitle')) for p in planned}
                eps |= {episode_key(p.get('disp_title'), p.get('disp_subtitle'))
                        for p in tvh.call('dvr/entry/grid_finished', limit=100000).get('entries', [])}
            for e in new:
                ep = episode_key(e.get('title'), e.get('subtitle'))
                if e['eventId'] in by_event or self.rec_key(e) in by_time or (it.get('record_dedup') and ep in eps):
                    skip.append(e)
                else:
                    todo.append(e)
                    if it.get('record_dedup'):
                        eps.add(ep)
            if len(todo) > AUTO_MAX:
                if warned.get(it['id']) != len(todo):
                    warned[it['id']] = len(todo)
                    changed = True
                    print('Favoriten: %s – %d Treffer, zu viele zum automatischen Aufnehmen' % (it['term'], len(todo)),
                          flush=True)
                    jobs.notify(_('srv.fav_rec_many', term=it['term'], n=len(todo)), _('srv.fav_rec_many_text'),
                                'warning', 3, click='#fav')
                continue
            if warned.pop(it['id'], None) is not None:
                changed = True
            ok = []
            for e in todo:
                try:
                    res = tvh.call('dvr/entry/create_by_event', event_id=int(e['eventId']), config_uuid='')
                    uuid = res.get('uuid') or []
                    uuid = uuid[0] if isinstance(uuid, list) and uuid else uuid
                    if uuid:
                        tvh.call('idnode/save', node=json.dumps({'uuid': uuid,
                                                                 'comment': _('srv.fav_rec_comment', term=it['term'])}))
                        ok.append(e)
                except (OSError, ValueError) as err:
                    print('Favoriten: Aufnahme %s nicht angelegt: %s' % (e.get('title'), err), flush=True)
                    continue
                handled.add(self.rec_key(e))
            handled.update(self.rec_key(e) for e in skip)
            if handled != set(done.get(it['id'], [])):
                done[it['id']] = sorted(handled)
                changed = True
            if ok:
                print('Favoriten: %s – %d Aufnahmen geplant' % (it['term'], len(ok)), flush=True)
                lines = ['%s %s · %s' % (time.strftime('%d.%m. %H:%M', time.localtime(e['start'])), e.get('title') or '',
                                         e.get('channelName') or '') for e in ok[:5]]
                if len(ok) > 5:
                    lines.append(_('srv.fav_n_more', n=len(ok) - 5))
                jobs.notify(_('srv.fav_rec_title', term=it['term'], n=len(ok)), '\n'.join(lines), 'red_circle', 3,
                            click='#rec')
        if changed:
            jobs.save_state()

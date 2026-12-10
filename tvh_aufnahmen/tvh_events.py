"""Benachrichtigungen von TVHeadend empfangen, statt regelmäßig nachzufragen.

TVHeadend meldet Änderungen über /comet/poll (dieselbe Schnittstelle nutzt seine eigene Weboberfläche): Die
Anfrage wartet bis zu 10 Sekunden auf Neuigkeiten; nach einer Pause (PAUSE) folgt die nächste. Das kostet
praktisch nichts. Uns interessieren Änderungen an Aufnahmen („dvrentry“: create/change/delete) – dann
sieht die App nach fertigen Aufnahmen (ntfy) und neuer Arbeit für die Werbeerkennung, statt das jede Minute zu
tun. Reißt die Verbindung ab (TVHeadend neu gestartet …), gilt sie als nicht verfügbar, und die Aufgaben fallen auf
ihre regelmäßigen Abfragen zurück (siehe alive)."""
import json
import threading
import time
import urllib.parse

ALIVE = 120  # Sekunden: so lange nach der letzten erfolgreichen Abfrage gilt der Empfang als verfügbar
# Pause zwischen zwei Abfragen: Arbeiten Tuner, meldet TVHeadend etwa jede Sekunde ihren Status – ohne Pause käme
# die Abfrage mehrmals pro Sekunde zurück. Länger als knapp eine Minute geht nicht: Ein Postfach, das 60 s nicht
# abgeholt wurde, löscht TVHeadend samt Meldungen (comet.c, MAILBOX_STALE_TIMEOUT).
PAUSE = 40  # mit den bis zu 10 s Wartezeit der Abfrage sicher unter 60 s


class TvhEvents:
    def __init__(self, app, start=True):
        self.app = app
        self.boxid = None
        self.last_ok = 0
        self.dvr_changed = threading.Event()  # seit der letzten Auswertung hat sich an Aufnahmen etwas geändert
        self.listeners = []  # Funktionen, die bei Änderungen an Aufnahmen aufgerufen werden
        self.epg_listeners = []  # fn(geänderte, gelöschte eventIds) – bei Änderungen im Programm
        self.reset_listeners = []  # fn() – neues Postfach: Meldungen können gefehlt haben
        self.channel_listeners = []  # fn() – Sender oder Senderlisten (Tags) geändert
        if start:
            threading.Thread(target=self.loop, daemon=True).start()

    @property
    def alive(self):
        return time.time() - self.last_ok < ALIVE

    def on_dvr_change(self, fn):
        self.listeners.append(fn)

    def on_epg_change(self, fn):
        """fn(changed, deleted) – eventIds; muss sofort zurückkehren (nur merken), sonst verzögert sie die
        nächste Abfrage, und TVHeadend löscht das Postfach."""
        self.epg_listeners.append(fn)

    def on_epg_reset(self, fn):
        self.reset_listeners.append(fn)

    def on_channel_change(self, fn):
        self.channel_listeners.append(fn)

    def _call(self, fns, *args):
        for fn in fns:
            try:
                fn(*args)
            except Exception as e:  # ein Fehler darf den Empfang nicht beenden
                print('Benachrichtigung: %s' % e)

    def poll(self):
        q = '?' + urllib.parse.urlencode({'boxid': self.boxid}) if self.boxid else ''
        body, _ctype = self.app.tvh.get('/comet/poll' + q)
        return json.loads(body or b'{}')

    def loop(self):
        while True:
            try:
                r = self.poll()
            except (OSError, ValueError):
                self.boxid = None  # TVHeadend weg oder neu gestartet – später mit neuem Postfach
                time.sleep(30)
                continue
            self.handle(r)
            time.sleep(PAUSE)

    def handle(self, r):
        """Eine Antwort von /comet/poll auswerten."""
        box = r.get('boxid') or self.boxid
        if box != self.boxid:  # erster Abruf, nach einem Fehler oder TVHeadend neu gestartet: evtl. Lücke
            self.boxid = box
            self._call(self.reset_listeners)
        self.last_ok = time.time()
        msgs = r.get('messages') or []
        if any(m.get('notificationClass') in ('channel', 'channeltag') for m in msgs):
            self._call(self.channel_listeners)
        if any(m.get('notificationClass') == 'dvrentry' for m in msgs):
            self.dvr_changed.set()
            self._call(self.listeners)
        # Programm: TVHeadend meldet eventIds neuer/geänderter (create, update) und gelöschter Sendungen
        changed, deleted = set(), set()
        for m in msgs:
            if m.get('notificationClass') == 'epg':
                for k in ('create', 'update'):
                    changed.update(int(i) for i in m.get(k) or [] if str(i).isdigit())
                deleted.update(int(i) for i in m.get('delete') or [] if str(i).isdigit())
        if changed or deleted:
            self._call(self.epg_listeners, changed - deleted, deleted)

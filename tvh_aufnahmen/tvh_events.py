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
        if start:
            threading.Thread(target=self.loop, daemon=True).start()

    @property
    def alive(self):
        return time.time() - self.last_ok < ALIVE

    def on_dvr_change(self, fn):
        self.listeners.append(fn)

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
        self.boxid = r.get('boxid') or self.boxid
        self.last_ok = time.time()
        if any(m.get('notificationClass') == 'dvrentry' for m in r.get('messages') or []):
            self.dvr_changed.set()
            for fn in self.listeners:
                try:
                    fn()
                except Exception as e:  # ein Fehler darf den Empfang nicht beenden
                    print('Benachrichtigung dvrentry: %s' % e)

"""Unit-Tests der reinen Funktionen (ohne TVHeadend): python3 -m unittest discover -s tests"""
import base64
import json
import shutil
import math
import contextlib
import io
import types
import os
import hashlib
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from tvh_aufnahmen import (ads, hts_import, idle, logo, power, repeats, rss, sound, auth, channels, cutter, epg, favorites, frames, joins, keyindex, learn, marks, metafile, onair, player, posters, previews, programme, reception, recordings, scan, schedule,
                          seasons, htsp, shift, timeshift, tsbuffer,  # noqa: E402
                          settings_backup, tvh, tvh_events)
from tvh_aufnahmen.config import App  # noqa: E402


class Werbung(unittest.TestCase):
    def test_versatz(self):
        # Block am Anfang und am Ende bleibt verankert, dazwischen wird verschoben
        blocks = [[0.0, 294.6], [2528.96, 3083.36], [8800.0, 8821.0]]
        self.assertEqual(ads.shifted(blocks, 8821.0, 5, 20),
                         [[0.0, 314.6], [2533.96, 3103.36], [8805.0, 8821.0]])

    def test_versatz_nicht_bei_wiederholung(self):
        a = ads.Ads.__new__(ads.Ads)
        a.settings = lambda: {'start': 5, 'end': 20, 'gap': 0}
        r = {'ads': [[100.0, 200.0], [500.0, 800.0]], 'duration': 1000.0, 'repeats': [{'block': 1}]}
        self.assertEqual(a.blocks(r), [[105.0, 220.0], [500.0, 800.0]])

    def test_mindestabstand(self):
        # 40 s Vorschau mit Logo mitten in der Werbung: bei 60 s Mindestabstand ein Block, 0 = aus
        blocks = [[1000.0, 1300.0], [1340.0, 1500.0], [3000.0, 3200.0]]
        self.assertEqual(ads.merged(blocks, 60), [[1000.0, 1500.0], [3000.0, 3200.0]])
        self.assertEqual(ads.merged(blocks, 0), blocks)

    def test_zu_kurz_faellt_weg(self):
        self.assertEqual(ads.shifted([[100.0, 101.5]], 1000.0, 1, 0), [])

    def test_edl(self):
        with tempfile.NamedTemporaryFile('w', suffix='.edl', delete=False) as f:
            f.write('0.00\t294.60\t0\n2528.96\t3083.36\t0\nkaputt\n')
        try:
            self.assertEqual(ads.read_edl(f.name), [[0.0, 294.6], [2528.96, 3083.36]])
        finally:
            os.remove(f.name)


class Suchlauf(unittest.TestCase):
    def test_sprachcodes(self):
        self.assertEqual(scan.lang_code('ger'), 'deu')
        self.assertEqual(scan.lang_code('DEU'), 'deu')
        self.assertEqual(scan.lang_code('und'), '')

    def test_dienst_noch_da(self):
        now = time.time()
        ok = {'last_seen': now, 'enabled': True, 'auto': 0, 'svcname': 'ZDF HD'}
        self.assertTrue(scan.alive(ok, now - 100))
        self.assertFalse(scan.alive(dict(ok, auto=scan.MISSING), now - 100))  # fehlt in PAT/SDT
        self.assertFalse(scan.alive(dict(ok, svcname='Service 4932'), now - 100))  # nur Platzhaltername
        self.assertFalse(scan.alive(dict(ok, last_seen=now - 10 ** 6), now - 100))


class Empfang(unittest.TestCase):
    def test_transpondername(self):
        self.assertEqual(reception.mux_name('11362H in DVB-S Netzwerk'), '11362H')
        self.assertEqual(reception.mux_name('DVB-S Netzwerk/11493.75H'), '11493.75H')
        self.assertEqual(reception.mux_name(''), '')


class Programm(unittest.TestCase):
    def test_uhrzeit(self):
        self.assertEqual(epg._minutes('20:15'), 20 * 60 + 15)
        self.assertIsNone(epg._minutes('Any'))

    def test_filter_fenster_ueber_mitternacht(self):
        ok = epg.event_filter({'start': '23:00', 'start_window': '01:00'}, [])
        at = lambda h, m: datetime(2026, 12, 1, h, m).timestamp()
        self.assertTrue(ok({'start': at(23, 30), 'stop': at(23, 59)}))
        self.assertTrue(ok({'start': at(0, 30), 'stop': at(1, 30)}))
        self.assertFalse(ok({'start': at(12, 0), 'stop': at(13, 0)}))

    def test_filter_sender_und_dauer(self):
        ok = epg.event_filter({'channel': 'a', 'minduration': 3600}, [])
        s = datetime(2026, 12, 1, 20, 15).timestamp()
        self.assertTrue(ok({'channelUuid': 'a', 'start': s, 'stop': s + 5400}))
        self.assertFalse(ok({'channelUuid': 'b', 'start': s, 'stop': s + 5400}))
        self.assertFalse(ok({'channelUuid': 'a', 'start': s, 'stop': s + 1800}))


class Bilder(unittest.TestCase):
    def test_titelvergleich(self):
        self.assertTrue(posters.same_title("Agatha Christie's Poirot", 'Agatha Christies Poirot'))
        self.assertEqual(posters.search_titles('Inside (S01/E03)'), ['Inside'])
        self.assertEqual(posters.search_titles('Relive: Spiel - Teil 2'), ['Relive: Spiel - Teil 2', 'Relive'])


class Anmeldung(unittest.TestCase):
    def test_passwort(self):
        h = auth.hash_password('geheim123')
        self.assertTrue(auth.check_password('geheim123', h))
        self.assertFalse(auth.check_password('falsch', h))
        self.assertFalse(auth.check_password('x', 'kaputt'))

    def test_ipv4_in_ipv6(self):
        self.assertEqual(str(auth.plain_ip('::ffff:192.168.1.5')), '192.168.1.5')


class Konfiguration(unittest.TestCase):
    def test_gleichzeitig_aendern(self):
        """Viele Threads ändern verschiedene Schlüssel – keiner darf verloren gehen (App.change)."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'cfg.json')
            app = App(path, {'tvh': 'http://localhost:9981'})
            ts = [threading.Thread(target=app.change, kwargs={'k%d' % i: i}) for i in range(40)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            with open(path) as f:
                saved = json.load(f)
            self.assertEqual({k: saved[k] for k in saved if k.startswith('k')}, {'k%d' % i: i for i in range(40)})
            app.change(k1=None)  # None entfernt
            with open(path) as f:
                self.assertNotIn('k1', json.load(f))


class Kennungen(unittest.TestCase):
    """Nach einem Neustart vergibt TVHeadend Kennungen neu – das Detailfenster muss trotzdem die richtige zeigen."""
    def test_archiv_statt_fremder_sendung(self):
        class FakeTvh:
            @staticmethod
            def call(path, **kw):  # Kennung 376403 gehört jetzt einer anderen Sendung
                return {'entries': [{'eventId': 376403, 'title': 'Sea Patrol', 'channelUuid': 'crime', 'start': 2}]}

        class FakeArchive:
            @staticmethod
            def at(channel, start):
                return {'eventId': 376403, 'title': 'Die Simpsons', 'channelUuid': channel, 'start': start}

            @staticmethod
            def find(event_id):
                return None
        ev = epg.load_event(FakeTvh(), FakeArchive(), 376403, 'pro7', 1795548180)
        self.assertEqual((ev['title'], ev['archived']), ('Die Simpsons', True))
        # ohne Sender/Startzeit (alte Aufrufe) wie bisher die Sendung aus TVHeadend
        self.assertEqual(epg.load_event(FakeTvh(), FakeArchive(), 376403)['title'], 'Sea Patrol')
        # passt Sender und Startzeit, gilt TVHeadend
        self.assertEqual(epg.load_event(FakeTvh(), FakeArchive(), 376403, 'crime', 2)['title'], 'Sea Patrol')


class DateienOhneEintrag(unittest.TestCase):
    """Nicht eingetragene Dateien löschen – nur sichere."""
    def test_nur_sichere_dateien(self):
        from tvh_aufnahmen import recordings
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as outside:
            rec = os.path.join(d, 'rec')
            os.makedirs(os.path.join(rec, '.tvh-aufnahmen-schnitt'))
            old = time.time() - 3600
            files = {}
            for name in ('rest.ts', 'eingetragen.ts', 'neu.ts', '.tvh-aufnahmen-schnitt/prep.ts'):
                files[name] = os.path.join(rec, name)
                open(files[name], 'w').close()
                if name != 'neu.ts':
                    os.utime(files[name], (old, old))
            files['aussen'] = os.path.join(outside, 'x.ts')
            open(files['aussen'], 'w').close()
            os.utime(files['aussen'], (old, old))

            class FakeTvh:
                @staticmethod
                def entries():
                    return [{'filename': files['eingetragen.ts']}, {'uuid': 'ohne'}]
            r = recordings.delete_unknown(FakeTvh(), rec, list(files.values()) + [os.path.join(rec, 'fehlt.ts')])
            self.assertEqual(r['deleted'], 1)
            self.assertFalse(os.path.exists(files['rest.ts']))
            self.assertEqual(sorted(r['skipped']), ['eingetragen.ts', 'fehlt.ts', 'neu.ts', 'prep.ts', 'x.ts'])
            self.assertTrue(all(os.path.exists(f) for k, f in files.items() if k != 'rest.ts'))


class SchnittArbeitsdateien(unittest.TestCase):
    """Dateien, die die App gerade schreibt, gehören nicht unter „Nicht eingetragene Dateien“; Reste nach einem
    Neustart räumt sie selbst weg."""
    def test_versteckt_und_aufgeraeumt(self):
        from tvh_aufnahmen import files
        with tempfile.TemporaryDirectory() as d:
            sub = os.path.join(d, 'Doku')
            os.makedirs(os.path.join(d, cutter.PREP_DIRNAME))
            os.makedirs(sub)
            rec = os.path.join(sub, 'Amerikaner.ts')
            tmp = cutter.tmp_path(rec)
            self.assertEqual(tmp, os.path.join(sub, '.Amerikaner.schnitt-tmp.ts'))
            old_visible = os.path.join(sub, 'Alt.schnitt-tmp.ts')  # Rest aus früheren Versionen
            prep = os.path.join(d, cutter.PREP_DIRNAME, 'abc.ts')
            for f in (rec, tmp, old_visible, prep):
                open(f, 'w').close()
            self.assertEqual(sorted(files.scan(d)), sorted([rec, old_visible]))
            self.assertEqual(sorted(cutter.leftovers(d)), sorted([tmp, old_visible, prep]))


class FavoritenTakt(unittest.TestCase):
    """Favoriten-Abgleich stündlich oder alle 6/12/24 h ab einer Uhrzeit."""
    def make(self, refresh=None):
        class FakeTvh:
            calls = 0

            def call(self, path, **kw):
                if path == 'epg/events/grid':
                    self.calls += 1
                return {'entries': []}

        class FakeApp:
            cfg = {'fav_refresh': refresh} if refresh else {}
            tvh = FakeTvh()

            def change(self, **kw):
                self.cfg = dict(self.cfg, **kw)
        return favorites.Favorites(FakeApp())

    def test_naechster_abgleich(self):
        at = lambda d, h, m: datetime(2026, 12, d, h, m).timestamp()  # noqa: E731
        self.assertEqual(self.make().next_refresh(at(8, 10, 0)), at(8, 11, 0))
        daily = self.make({'hours': 24, 'at': 4 * 60 + 30})
        self.assertEqual(daily.next_refresh(at(8, 3, 0)), at(8, 4, 30))
        self.assertEqual(daily.next_refresh(at(8, 4, 30)), at(9, 4, 30))
        six = self.make({'hours': 6, 'at': 5 * 60})
        self.assertEqual([datetime.fromtimestamp(six.next_refresh(at(8, h, 1))).hour for h in (4, 5, 11, 17, 23)],
                         [5, 11, 17, 23, 5])
        self.assertEqual(self.make({'hours': 7}).refresh_cfg(), (1, 0))  # ungültig: stündlich

    def test_laden_nur_zur_uhrzeit(self):
        fav = self.make({'hours': 24, 'at': 0})
        fav.epg()
        self.assertEqual(fav.app.tvh.calls, 1)
        fav.epg()
        self.assertEqual(fav.app.tvh.calls, 1)  # noch vor Mitternacht: kein Neuabruf
        fav.loaded = fav.next_refresh(time.time()) - 86400 - 1  # zuletzt vor der letzten Mitternacht
        fav.epg()
        self.assertEqual(fav.app.tvh.calls, 2)
        info = fav.configure({'hours': 12, 'at': 90})
        self.assertEqual((info['hours'], info['at'], fav.loaded), (12, 90, 0))
        with self.assertRaises(ValueError):
            fav.configure({'hours': 5})

    def test_vergangenes_weglassen(self):
        fav = self.make()
        now = time.time()
        fav.epg = lambda: ([{'eventId': 1, 'title': 'Tatort', 'start': now - 7200, 'stop': now - 3600},
                            {'eventId': 2, 'title': 'Tatort', 'start': now + 60, 'stop': now + 3600}], [])
        fav.loaded = 1
        self.assertEqual([e['eventId'] for e in fav.matches({'term': 'Tatort', 'fulltext': False})], [2])


class FavoritenAufnehmen(unittest.TestCase):
    """Favoriten mit „automatisch aufnehmen“: einmal je Sendung, schon Geplantes und Wiederholungen nicht doppelt."""
    def make(self, events, planned=(), finished=(), dedup=False):
        now = time.time()
        evs = [dict(e, channelUuid=e.get('channelUuid', 'c'), start=now + 600 * e['eventId'],
                    stop=now + 600 * e['eventId'] + 300) for e in events]

        class FakeTvh:
            created = []

            def call(self, path, **kw):
                if path == 'dvr/entry/grid_upcoming':
                    return {'entries': list(planned)}
                if path == 'dvr/entry/grid_finished':
                    return {'entries': list(finished)}
                if path == 'dvr/entry/create_by_event':
                    self.created.append(kw['event_id'])
                    return {'uuid': ['u%d' % kw['event_id']]}
                return {}

        class FakeApp:
            cfg = {'favorites': {'cats': [], 'items': [{'id': 'f1', 'term': 'Tatort', 'fulltext': False,
                                                        'record': True, 'record_dedup': dedup}]}}
            tvh = FakeTvh()

        class FakeJobs:
            state, sent = {}, []

            def notify(self, title, *a, **kw):
                self.sent.append(title)

            def save_state(self):
                pass
        fav = favorites.Favorites(FakeApp())
        fav.epg = lambda: (evs, [])
        return fav, FakeJobs(), evs

    def test_einmal_je_sendung(self):
        fav, jobs, evs = self.make([{'eventId': 1, 'title': 'Tatort'}, {'eventId': 2, 'title': 'Tatort'},
                                    {'eventId': 3, 'title': 'Polizeiruf'}],
                                   planned=[{'broadcast': 2, 'channel': 'c'}])
        fav.auto_record(jobs)
        self.assertEqual(fav.app.tvh.created, [1])  # 2 ist schon geplant, 3 trifft nicht
        self.assertEqual(len(jobs.sent), 1)
        fav.app.tvh.created.clear()
        fav.auto_record(jobs)  # gelöscht oder nicht: nicht noch einmal
        self.assertEqual(fav.app.tvh.created, [])

    def test_ohne_wiederholungen(self):
        fav, jobs, evs = self.make([{'eventId': 1, 'title': 'Tatort', 'subtitle': 'Der Fall'},
                                    {'eventId': 2, 'title': 'Tatort', 'subtitle': 'Der Fall'},
                                    {'eventId': 3, 'title': 'Tatort', 'subtitle': 'Alt'},
                                    {'eventId': 4, 'title': 'Tatort', 'subtitle': 'Neu'}],
                                   finished=[{'disp_title': 'Tatort', 'disp_subtitle': 'Alt'}], dedup=True)
        fav.auto_record(jobs)
        self.assertEqual(fav.app.tvh.created, [1, 4])

    def test_zu_viele(self):
        fav, jobs, evs = self.make([{'eventId': i, 'title': 'Tatort'} for i in range(1, favorites.AUTO_MAX + 2)])
        fav.auto_record(jobs)
        fav.auto_record(jobs)
        self.assertEqual((fav.app.tvh.created, len(jobs.sent)), ([], 1))  # nur einmal gemeldet


class GeplanteMehrfach(unittest.TestCase):
    """Geplante Aufnahmen mehrfach: Einzelaufnahmen löschen, Serientermine abschalten, laufende bleiben."""
    def test_loeschen_und_ueberspringen(self):
        u = lambda c: c * 32  # noqa: E731
        entries = [{'uuid': u('a')}, {'uuid': u('b'), 'autorec': 'x'}, {'uuid': u('c'), 'sched_status': 'recording'},
                   {'uuid': u('d'), 'autorec': 'x', 'enabled': False}, {'uuid': u('e')}]

        class FakeTvh:
            calls = []

            def call(self, path, **kw):
                if path == 'dvr/entry/grid_upcoming':
                    return {'entries': entries}
                self.calls.append((path, kw.get('uuid') or json.loads(kw['node'])))
                return {}
        tvh = FakeTvh()
        r = schedule.upcoming_bulk_cancel(tvh, [u(c) for c in 'abcd'])
        self.assertEqual(r, {'deleted': 1, 'disabled': 1, 'running': 1})
        self.assertEqual(tvh.calls, [('idnode/delete', u('a')),
                                     ('idnode/save', {'uuid': u('b'), 'enabled': False})])
        tvh.calls.clear()
        self.assertEqual(schedule.upcoming_bulk_enable(tvh, [u('a'), u('d')]), {'enabled': 1})
        tvh.calls.clear()
        r = schedule.upcoming_bulk_save(tvh, [u('a'), u('e')], {'stop_extra': 10, 'title': 'nein'})
        self.assertEqual((r, tvh.calls[1][1]), ({'saved': 2}, {'stop_extra': 10, 'uuid': u('e')}))
        with self.assertRaises(ValueError):
            schedule.upcoming_bulk_cancel(tvh, ['../x'])


class Uebersprungen(unittest.TestCase):
    """Abgeschaltete Termine (TVHeadend: „No service enabled“ unter fehlgeschlagen) sind kein Fehlschlag."""
    def test_skipped(self):
        from tvh_aufnahmen.tvh import skipped
        self.assertTrue(skipped({'enabled': False, 'status': 'No service enabled', 'errorcode': 204}))
        self.assertFalse(skipped({'enabled': True, 'status': 'No free adapter'}))
        self.assertFalse(skipped({'enabled': False, 'filename': '/rec/a.ts'}))  # abgeschaltet, aber aufgenommen


class Restzeit(unittest.TestCase):
    """Status: Fortschritt von comskip aus dem Log und geschätzte Restzeit."""
    def test_log_und_rest(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, 'comskip.log')
            with open(f, 'w') as fh:
                fh.write(' 0:51:39 - 157531 frames in 746.43 sec(211.05 fps), 1.00 sec(271.00 fps), 57%\r'
                         ' 0:52:13 - 159201 frames in 752.41 sec(211.59 fps), 1.01 sec(299.01 fps), 58%\r')
            self.assertEqual(ads.log_percent(f), 58)
            self.assertIsNone(ads.log_percent(f, os.path.getsize(f)))  # neuer Lauf, noch nichts geschrieben
            self.assertIsNone(ads.log_percent(os.path.join(d, 'fehlt.log')))
        self.assertEqual(ads.remaining(600, 50), 600)
        self.assertEqual(ads.remaining(100, 80), 25)
        self.assertIsNone(ads.remaining(30, 1))
        self.assertIsNone(ads.remaining(30, None))


class Strom(unittest.TestCase):
    """Stromverbrauch: geschätzte Leistung und Summen je Tag/Monat/Jahr."""
    def test_pmic(self):
        text = ('   3V3_SYS_A current(1)=0.10000000A\n VDD_CORE_A current(7)=4.00000000A\n'
                '   3V3_SYS_V volt(9)=3.30000000V\n VDD_CORE_V volt(15)=0.80000000V\n EXT5V_V volt(24)=5.1V\n')
        self.assertAlmostEqual(power.pmic_watts(text), 0.33 + 3.2)

    def test_schaetzung(self):
        w = power.estimate(3.53, [(True, 1.0, 0)], (2, 1))
        host = (3.53 * power.PI_FACTOR + power.PI_EXTRA) / power.PSU
        extra = (power.HDD[0] + power.TUNER[0] + power.TUNER[1]) / power.PSU
        self.assertEqual((w['source'], w['disks']), ('pmic', round(power.HDD[0] / power.PSU, 1)))
        self.assertAlmostEqual(w['total'], round(host + extra, 1))
        # ohne PMIC: aus der CPU-Last zwischen Leerlauf und Volllast (Steckdosenwerte)
        w = power.estimate(None, [(True, 0.0, 60)], (0, 0), load=(15, 45, 0.5))
        self.assertEqual((w['source'], w['host']), ('load', 30.0))
        self.assertAlmostEqual(w['total'], round(30 + power.HDD[1] / power.PSU, 1))

    def test_platte(self):
        on, idle, sleep = power.HDD
        self.assertAlmostEqual(power.disk_watts(power.HDD, 0.25, 0), idle + (on - idle) * 0.25)  # nach Auslastung
        self.assertEqual(power.disk_watts(power.HDD, 0.0, 60), idle)
        self.assertEqual(power.disk_watts(power.HDD, 0.0, power.STANDBY_AFTER), sleep)  # lange keine Zugriffe
        self.assertEqual(power.disk_watts((5, 1, 0), 2.0, 0), 5)  # Auslastung über 100 % (mehrere Warteschlangen)

    def test_modelle(self):
        self.assertEqual(power.model_defaults('Raspberry Pi 4 Model B', cpu=''), (3.0, 7.0))
        self.assertEqual(power.model_defaults('Intel Corporation Jasper Lake Client Platform', cpu=''), (6.0, 20.0))
        self.assertEqual(power.model_defaults('', 'x86_64', 'Intel(R) Celeron(R) N5105 @ 2.00GHz'), (6.0, 20.0))
        self.assertEqual(power.model_defaults('', 'x86_64', 'Intel(R) N100'), (6.0, 20.0))
        self.assertEqual(power.model_defaults('Intel NUC13ANHi7', 'x86_64', ''), (8.0, 45.0))
        self.assertEqual(power.model_defaults('MSI MS-7C56', 'x86_64', 'AMD Ryzen 5 5600X'), power.PC_DEFAULT)
        self.assertEqual(power.model_defaults('', 'aarch64', ''), power.ARM_DEFAULT)

    def test_summen(self):
        now = datetime(2026, 12, 20, 15, 0).timestamp()
        days = {'2026-11-29': 100.0, '2026-11-30': 600.0, '2026-12-19': 700.0, '2026-12-20': 300.0}
        r = power.summarize(days, now)
        self.assertEqual((r['today'], r['yesterday'], r['month'], r['year']), (0.3, 0.7, 1.0, 1.7))
        self.assertEqual(r['avg_day'], 0.65)  # ohne den angebrochenen ersten Tag und ohne heute
        self.assertEqual((r['per_year'], r['since']), (237.2, '2026-11-29'))

    def test_zaehlen(self):
        class FakeTvh:
            def call(self, path, **kw):
                return {'entries': []}

        class FakeApp:
            tvh = FakeTvh()
            cfg = {'power': {'idle': 10, 'full': 20}}

            def change(self, **kw):
                self.cfg = dict(self.cfg, **kw)
        with tempfile.TemporaryDirectory() as d:
            p = power.Power(FakeApp(), os.path.join(d, 'strom.json'))
            t = datetime(2026, 12, 20, 12, 0).timestamp()
            p.sample(t)
            p.sample(t + 3600)  # Lücke: zählt nur MAX_GAP Sekunden
            wh = p.days['2026-12-20']
            self.assertAlmostEqual(wh, p.now['total'] * power.MAX_GAP / 3600)
            p.save()
            self.assertAlmostEqual(power.Power(FakeApp(), os.path.join(d, 'strom.json')).days['2026-12-20'], wh, 1)
            self.assertEqual(p.now['source'], 'load')  # eigene Werte gelten vor allem anderen
            self.assertTrue(10 <= p.now['host'] <= 20)
            self.assertFalse(p.configure({'idle': '', 'full': ''})['own'])
            with self.assertRaises(ValueError):
                p.configure({'idle': 30, 'full': 20})
            v = p.configure({'tuner_on': 0, 'tuner_off': 0})  # Tuner in der FRITZ!Box: 0 W
            self.assertEqual((v['tuner'], v['disk'], v['own']), ((0.0, 0.0), None, False))
            with self.assertRaises(ValueError):
                p.configure({'disk_on': 4})  # nur ein Wert der Gruppe
            with self.assertRaises(ValueError):
                p.configure({'disk_on': 1, 'disk_off': 2, 'disk_sleep': 0})  # Leerlauf über Betrieb
            self.assertEqual(p.configure({'disk_on': 2, 'disk_off': 0.7, 'disk_sleep': 0.2})['disk'], (2.0, 0.7, 0.2))
        w = power.estimate(None, [], (2, 1), load=(5, 10, 0), tuner=(0, 0))
        self.assertEqual((w['tuners'], w['total']), (0.0, 5.0))

    def test_satip_zaehlt_nicht(self):
        class FakeTvh:
            def call(self, path, **kw):
                return {'entries': [{'input': 'SAT>IP DVB-C Tuner #1 (192.168.178.1)', 'subs': 1},
                                    {'input': 'IPTV #0'}, {'input': 'DVBSky S960 : DVB-S #0', 'bps': 5}]}
        self.assertEqual(power.tuner_counts(FakeTvh()), (1, 1))


class RssFeeds(unittest.TestCase):
    """RSS: Favoriten-Treffer und „jetzt und danach“ je Sender einer Senderliste; Schlüssel."""
    def make(self):
        now = time.time()
        evs = [{'eventId': 1, 'channelUuid': 'a', 'channelName': 'Eins', 'title': 'Tatort', 'start': now - 600,
                'stop': now + 600, 'description': 'Krimi <spannend> & gut'},
               {'eventId': 2, 'channelUuid': 'a', 'channelName': 'Eins', 'title': 'Tagesthemen', 'start': now + 600,
                'stop': now + 1800},
               {'eventId': 3, 'channelUuid': 'a', 'channelName': 'Eins', 'title': 'Film', 'start': now + 1800,
                'stop': now + 7200},
               {'eventId': 4, 'channelUuid': 'b', 'channelName': 'Zwei', 'title': 'Tatort', 'start': now + 3600,
                'stop': now + 7200}]
        chans = [{'uuid': 'a', 'name': 'Eins', 'number': 1, 'tags': ['t1']},
                 {'uuid': 'b', 'name': 'Zwei', 'number': 2, 'tags': []}]

        class FakeFav:
            data = {'cats': [], 'items': [{'id': 'f', 'term': 'Tatort'}]}

            def epg(self):
                return evs, chans

            def matches(self, it):
                return [e for e in evs if it['term'] in e['title']]

        class FakeTvh:
            def call(self, path, **kw):
                return {'entries': [{'uuid': 't1', 'name': 'Meine Liste'}]}

        class FakeApp:
            cfg = {}
            favorites = FakeFav()
            tvh = FakeTvh()

            def change(self, **kw):
                self.cfg = dict(self.cfg, **kw)
        return FakeApp()

    def test_feeds(self):
        import xml.etree.ElementTree as ET
        app = self.make()
        root = ET.fromstring(rss.favorites_feed(app, 'http://x'))
        titles = [i.findtext('title') for i in root.iter('item')]
        self.assertEqual(len(titles), 2)
        self.assertIn('Krimi <spannend> & gut', root.find('.//item/description').text)
        rss.configure(app, {'tag': 't1', 'count': 2})
        root = ET.fromstring(rss.channels_feed(app, 'http://x'))
        titles = [i.findtext('title') for i in root.iter('item')]
        self.assertEqual(len(titles), 2)  # nur Sender „Eins“ (Senderliste), die laufende und die nächste
        self.assertTrue(titles[0].startswith('Eins · ') and 'Tatort' in titles[0] and 'Tagesthemen' in titles[1])
        with self.assertRaises(ValueError):
            rss.configure(app, {'count': 7})
        rss.configure(app, {'tag': '', 'count': 1})
        root = ET.fromstring(rss.channels_feed(app, 'http://x', tag='Meine Liste'))  # Name im Link
        self.assertEqual([i.findtext('title')[:4] for i in root.iter('item')], ['Eins'])
        with self.assertRaises(ValueError):
            rss.channels_feed(app, 'http://x', tag='gibt es nicht')

    def test_schluessel(self):
        app = self.make()
        self.assertFalse(rss.key_ok(app, 'x'))
        k = rss.key(app)
        self.assertTrue(rss.key_ok(app, k))
        self.assertNotEqual(rss.key(app, new=True), k)
        self.assertFalse(rss.key_ok(app, k))


class Temperatur(unittest.TestCase):
    """CPU-Temperatur: Prozessorsensor statt thermal_zone0 (auf manchen PCs die ACPI-Zone mit dauerhaft 0)."""
    def put(self, d, path, text):
        os.makedirs(os.path.dirname(os.path.join(d, path)), exist_ok=True)
        with open(os.path.join(d, path), 'w') as f:
            f.write(text)

    def test_sensorwahl(self):
        from tvh_aufnahmen.status import cpu_temp
        with tempfile.TemporaryDirectory() as d:
            self.put(d, 'thermal/thermal_zone0/type', 'acpitz\n')
            self.put(d, 'thermal/thermal_zone0/temp', '0\n')
            self.assertIsNone(cpu_temp(d))  # 0 °C ist kein Messwert
            self.put(d, 'thermal/thermal_zone1/type', 'x86_pkg_temp\n')
            self.put(d, 'thermal/thermal_zone1/temp', '47000\n')
            self.assertEqual(cpu_temp(d), 47.0)
            self.put(d, 'hwmon/hwmon2/name', 'coretemp\n')
            self.put(d, 'hwmon/hwmon2/temp1_label', 'Package id 0\n')
            self.put(d, 'hwmon/hwmon2/temp1_input', '45000\n')
            self.put(d, 'hwmon/hwmon2/temp2_label', 'Core 0\n')
            self.put(d, 'hwmon/hwmon2/temp2_input', '43000\n')
            self.assertEqual(cpu_temp(d), 45.0)


class HtsImport(unittest.TestCase):
    """Aufnahmen aus einer .hts-Sicherung (dvr/log): lesen aus Archiv/Ordner, Dateien suchen, Import-Vorschau."""
    def entries(self, old):
        u = lambda c: c * 32  # noqa: E731
        return {
            u('a'): {'title': {'ger': 'Tatort'}, 'subtitle': {'ger': 'Der Fall'}, 'description': {'ger': 'Krimi.'},
                     'channel': 'altuuid', 'channelname': 'Das Erste', 'start': 1700000000, 'stop': 1700005400,
                     'playposition': 12, 'files': [{'filename': old, 'size': 4}]},
            u('b'): {'title': {'ger': 'Geplant'}, 'start': 1900000000, 'stop': 1900003600},  # ohne Datei
            u('c'): None}  # kaputt

    def write_sources(self, d, old):
        import io
        import zipfile
        import tarfile as tf
        ents = self.entries(old)
        data = {k: (json.dumps(v).encode() if v is not None else b'{kaputt') for k, v in ents.items()}
        tgz, zp, folder = os.path.join(d, 'b.tar.gz'), os.path.join(d, 'b.zip'), os.path.join(d, 'kopie')
        with tf.open(tgz, 'w:gz') as tar:
            for k, v in data.items():
                ti = tf.TarInfo('.hts/tvheadend/dvr/log/' + k)
                ti.size = len(v)
                tar.addfile(ti, io.BytesIO(v))
            ti = tf.TarInfo('.hts/tvheadend/config')
            ti.size = 2
            tar.addfile(ti, io.BytesIO(b'{}'))
        with zipfile.ZipFile(zp, 'w') as z:
            for k, v in data.items():
                z.writestr('tvheadend/dvr/log/' + k, v)
        for k, v in data.items():
            os.makedirs(os.path.join(folder, 'dvr', 'log'), exist_ok=True)
            with open(os.path.join(folder, 'dvr', 'log', k), 'wb') as f:
                f.write(v)
        return tgz, zp, folder

    def test_quellen(self):
        with tempfile.TemporaryDirectory() as d:
            for src in self.write_sources(d, '/alt/platte/Tatort/Tatort.ts'):
                r = hts_import.load(src)
                self.assertEqual((r['total'], len(r['entries'])), (2, 1))  # kaputt übersprungen, geplant ohne Datei
                e = r['entries'][0]
                self.assertEqual((e['name'], e['size'], e['title'], e['subtitle'], e['description']),
                                 ('Tatort.ts', 4, 'Tatort', 'Der Fall', 'Krimi.'))
                self.assertEqual((e['channelname'], e['playposition']), ('Das Erste', 12))
            os.makedirs(os.path.join(d, 'leer'))
            with self.assertRaises(ValueError):
                hts_import.load(os.path.join(d, 'leer'))  # keine Einträge
            einzeln = os.path.join(d, 'einzeln')  # nur die Eintragsdatei, nicht unter dvr/log
            os.makedirs(einzeln)
            with open(os.path.join(einzeln, 'a' * 32), 'w') as f:
                json.dump(self.entries('/x/Tatort.ts')['a' * 32], f)
            with open(os.path.join(einzeln, 'b' * 32), 'w') as f:
                json.dump({'name': 'Das Erste', 'number': 1}, f)  # z. B. ein Sender – keine Aufnahme
            self.assertEqual([e['title'] for e in hts_import.load(einzeln)['entries']], ['Tatort'])

    def test_import_mit_sicherungsdaten(self):
        from tvh_aufnahmen import recordings
        with tempfile.TemporaryDirectory() as d:
            fn = os.path.join(d, 'Tatort.ts')
            with open(fn, 'wb') as f:
                f.write(b'1234')
            created = []

            class FakeTvh:
                def call(self, path, **kw):
                    created.append(json.loads(kw['conf']))
                    return {'uuid': 'neu'}
            recordings.do_import(FakeTvh(), d, 'ger', {'path': fn, 'title': 'Tatort', 'description': 'Krimi.',
                                                       'start': 1700000000, 'stop': 1700005400, 'channelname': 'Das Erste',
                                                       'start_extra': 2, 'stop_extra': 10, 'playposition': 12,
                                                       'playcount': 'x'})
            c = created[0]
            self.assertEqual((c['start_extra'], c['stop_extra'], c['playposition']), (2, 10, 12))
            self.assertNotIn('playcount', c)  # nur ganze Zahlen

    def test_ordnerliste(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'B'))
            os.makedirs(os.path.join(d, 'a'))
            os.makedirs(os.path.join(d, '.versteckt'))
            r = hts_import.subdirs(d)
            self.assertEqual((r['dirs'], r['parent']), (['a', 'B'], os.path.dirname(d)))


class Timeshift(unittest.TestCase):
    """Puffer im Format von TVHeadend 4.3 nachgebaut: Bild alle 40 ms, I-Bild alle 0,4 s, zwei Tonspuren."""
    KIND = 7

    def frame(self, i):
        body = hashlib.sha256(b'bild%d' % i).digest() * 20
        if self.KIND == 7:
            return b'', (b'\0\0\1\xb3kopf' if i % 10 == 0 else b'') + b'\0\0\1\0' + body.replace(b'\0', b'x')
        meta = b'\0\0\0\1\x67sps\0\0\0\1\x68pps' if i % 10 == 0 else b''
        return meta, meta + b'\0\0\0\1\x09\x50\0\0\0\1\x01' + body.replace(b'\0', b'x')

    def sound(self, i, track):
        return b'\xff\xfd' + hashlib.sha256(b'ton%d-%d' % (track, i)).digest() * 6

    def packet(self, comp, track, ts, key, time, meta, data):
        b = struct.pack('<Qiq', 76, 0, time) + struct.pack('<qqqiiBBBBB', ts, ts, ts - 9000, 3600, 1, comp, 0, track, 0,
                                                           1 if key else 3).ljust(64, b'\0')
        return b + struct.pack('<Q', len(meta)) + meta + struct.pack('<Q', len(data)) + data

    def buffer(self, folder, seconds=180, epoch=1000000.0):
        for m in range(0, seconds, 60):
            fn = os.path.join(folder, 'tvh-%d' % (m * 1000000 + 76))
            with open(fn, 'wb') as f:
                for i in range(m * 25, min(seconds, m + 60) * 25):
                    meta, data = self.frame(i)
                    at = i * 40000
                    f.write(self.packet(self.KIND, 2, 90000 + i * 3600, i % 10 == 0, at, meta, data))
                    for t in (3, 4):
                        f.write(self.packet(8, t, 90000 + i * 3600, False, at, b'', self.sound(i, t)))
                    if i % 100 == 0:
                        f.write(struct.pack('<Qiq', 12 + 5, 4, at) + b'sig..')
                f.write(b'\0' * 8)
            os.utime(fn, (epoch + m + 60, epoch + m + 60))
        return timeshift.read_dir(folder)[0]

    def recording(self, fn, first, last, offset):
        """Eine Aufnahme desselben Senders, die mitten zwischen zwei I-Bildern beginnt."""
        kind = tsbuffer.VIDEO[self.KIND] and self.KIND
        psi = tsbuffer.make_tables([{'kind': kind, 'pid': 511}, {'kind': 8, 'pid': 512}, {'kind': 8, 'pid': 515}], 511)
        with open(fn, 'wb') as f:
            w = tsbuffer.Writer(f, psi, 511, {2: (511, 0xe0), 3: (512, 0xc0), 4: (515, 0xc0)}, offset)
            for x in psi:
                w.raw(x)
            for i in range(first, last):
                meta, data = self.frame(i)
                ts = 90000 + i * 3600
                w.packet(tsbuffer.Packet(self.KIND, 2, ts, ts, ts - 9000, i % 10 == 0, 0, meta, data))
                for t in (3, 4):
                    w.packet(tsbuffer.Packet(8, t, ts, ts, ts, False, 0, b'', self.sound(i, t)))

    def test_anfang_davorsetzen(self):
        with tempfile.TemporaryDirectory() as d:
            files, rec, out = self.buffer(d), os.path.join(d, 'rec.ts'), os.path.join(d, 'out.ts')
            offset = tsbuffer.WRAP - 90000 * 60  # die 33-Bit-Zeit läuft mitten im Anfang über
            self.recording(rec, 2503, 6000, offset)
            before = open(rec, 'rb').read()
            at, extra = tsbuffer.join(files, rec, out, 30.1e6)
            self.assertEqual((at, round(extra, 2)), (30000000, round((2502 - 750) * 0.04, 2)))
            data = open(out, 'rb').read()
            self.assertEqual(open(rec, 'rb').read(), before)
            self.assertEqual(len(data) % 188, 0)
            units = list(tsbuffer.pes_units(data))
            for pid in (511, 512, 515):  # jedes Bild und jeder Ton genau einmal, gleichmäßige Zeiten
                ts = [u.pts for u in units if u.pid == pid]
                self.assertEqual({tsbuffer.diff(b, a) for a, b in zip(ts, ts[1:])}, {3600}, pid)
                self.assertEqual(ts[0], (90000 + 750 * 3600 + offset) % tsbuffer.WRAP)
            video = [tsbuffer.picture(self.KIND, u.data) for u in units if u.pid == 511]
            self.assertEqual(video, [tsbuffer.picture(self.KIND, self.frame(i)[1]) for i in range(750, 750 + len(video))])

    def test_kein_anschluss(self):
        with tempfile.TemporaryDirectory() as d:
            files, rec = self.buffer(d, 60), os.path.join(d, 'rec.ts')
            self.recording(rec, 9000, 12000, 0)
            with self.assertRaises(LookupError):
                tsbuffer.join(files, rec, os.path.join(d, 'out.ts'), 0)

    def test_aufbau(self):
        with tempfile.TemporaryDirectory() as d:
            fn = self.buffer(d, 60)[0]
            data = open(fn, 'rb').read()
            whole = len(list(tsbuffer.packets(fn)))
            self.assertEqual(whole, 60 * 25 * 3)
            for cut in (5000, 5001, 5030, 5077, 5100):  # wird gerade geschrieben: angefangener Satz am Ende
                open(fn, 'wb').write(data[:cut])
                self.assertLess(len(list(tsbuffer.packets(fn))), whole)
            open(fn, 'wb').write(struct.pack('<Qiq', 72, 0, 0) + b'\0' * 200)  # anderer Aufbau
            with self.assertRaises(tsbuffer.Unreadable):
                list(tsbuffer.packets(fn))

    def test_zuordnung(self):
        with tempfile.TemporaryDirectory() as d:
            self.buffer(d)
            files, epoch = timeshift.read_dir(d)
            self.assertEqual((len(files), round(epoch)), (3, 1000000))
        subs = [{'channel': 'A', 'title': 'Kodi', 'start': 1000}, {'channel': 'B', 'title': 'Kodi', 'start': 2000},
                {'channel': 'C', 'title': 'DVR: Film', 'start': 1000}, {'channel': 'D', 'title': 'epggrab', 'start': 2000}]
        self.assertEqual(timeshift.assign({'1': 1000.6, '2': 1999.8, '3': 1500}, subs), {'1': 'A', '2': 'B'})
        subs.append({'channel': 'E', 'title': 'Kodi 2', 'start': 1002})  # zwei Zuschauer zugleich: lieber nichts
        self.assertEqual(timeshift.assign({'1': 1000.6, '2': 1999.8}, subs), {'2': 'B'})

    def test_sichern(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, 'puffer'), os.path.join(d, 'sicher')
            os.mkdir(src)
            os.mkdir(dst)
            self.buffer(src, 240)
            ts = timeshift.Timeshift.__new__(timeshift.Timeshift)
            job = {'src': src, 'dir': dst, 'epoch': 1000000.0, 'want': 1000080, 'until': 1000130, 'state': 'collect'}
            ts.collect(job)
            self.assertEqual((sorted(os.listdir(dst)), job['state']), (['tvh-120000076', 'tvh-60000076'], 'wait'))
            shutil.rmtree(src)  # umgeschaltet: TVHeadend löscht den Puffer
            self.assertGreater(os.path.getsize(os.path.join(dst, 'tvh-60000076')), 100000)

    def test_bremse(self):
        with tempfile.TemporaryDirectory() as d:
            files, rec, out = self.buffer(d, 60), os.path.join(d, 'rec.ts'), os.path.join(d, 'out.ts')
            self.recording(rec, 1003, 3000, 0)
            state, slept = ['stream'], []
            with unittest.mock.patch.object(timeshift.time, 'sleep', slept.append), \
                    unittest.mock.patch.object(timeshift, 'SYNC', 1024 * 1024):
                tsbuffer.join(files, rec, out, 0, timeshift.Pace(lambda: state[0]))  # jemand schaut: gebremst
                self.assertTrue(slept)
                slept.clear()
                state[0] = None
                tsbuffer.join(files, rec, out, 0, timeshift.Pace(lambda: state[0]))  # Leerlauf: volle Fahrt
                self.assertFalse(slept)
                state[0] = 'rec'
                with self.assertRaises(tsbuffer.Stopped):
                    tsbuffer.join(files, rec, out, 0, timeshift.Pace(lambda: state[0]))

    @contextlib.contextmanager
    def gesichert(self, install=None):
        """Eine fertige Aufnahme, deren Anfang gesichert ist und auf die Antwort wartet."""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'sicher')
            os.mkdir(src)
            self.buffer(src, 60)
            rec = os.path.join(d, 'rec.ts')
            self.recording(rec, 1003, 3000, 0)
            info = {'filename': rec, 'sched_status': 'completed', 'start': 1000000, 'stop': 1000120}
            done = []

            def put(uuid, pl, tmp, keep, title):
                done.append((uuid, pl['front']))
                return {'uuid': 'neu'}
            app = types.SimpleNamespace(recdir=d, cfg={}, tvh=None, ads=None, jobs=types.SimpleNamespace(notify=lambda *a: None),
                                        cutter=types.SimpleNamespace(running=None, prep={}, state={}, lock=threading.Lock(),
                                                                     install=install or put))
            job = {'dir': src, 'src': '/weg', 'epoch': 1000000.0, 'want': 1000000, 'until': 1000070, 'ev_start': 1000000,
                   'channel': 'c', 'name': 'C', 'kind': 'front', 'uuid': 'u', 'title': 'T', 'state': 'wait', 'ask': True}
            with unittest.mock.patch.object(timeshift, 'STATE', os.path.join(d, 'state.json')), \
                    unittest.mock.patch.object(timeshift, 'HEADROOM', 0), \
                    unittest.mock.patch.object(timeshift, 'entry_info', lambda tvh, u: info), \
                    unittest.mock.patch.object(timeshift, 'probe', lambda fn: (os.path.getsize(fn) / os.path.getsize(rec) * 79.88, 0)):
                ts = timeshift.Timeshift(app)
                ts.state['jobs'].append(job)
                ts.busy = lambda: 'rec'  # nebenher läuft eine Aufnahme
                yield ts, job, info, done
                self.fertig(ts)

    def fertig(self, ts):
        end = time.time() + 20
        while (ts.running or ts.app.cutter.running) and time.time() < end:  # sonst hielte er Prozesse anderer Tests an
            time.sleep(0.01)
        self.assertFalse(ts.running)

    def test_auf_wunsch_davorsetzen(self):
        with self.gesichert() as (ts, job, info, done):
            ts.busy = lambda: None
            ts.step()  # von selbst geschieht nichts, und die Werbesuche wartet nicht
            self.assertEqual((ts.running, ts.pending('u'), ts.status()['jobs'][0]['ask']), (None, False, True))
            ts.busy = lambda: 'rec'
            info['sched_status'] = 'recording'
            self.assertEqual(ts.offer('u'), {})
            with self.assertRaises(ValueError):
                ts.accept('u')
            info['sched_status'] = 'completed'
            self.assertEqual((ts.offer('u')['rec'], ts.offer('x')), (1000040, {}))
            with unittest.mock.patch.dict(timeshift.STREAMS, src=[info['filename']]):
                self.assertFalse(ts.accept('u')['jobs'][0]['ask'])  # läuft im Hintergrund, auch neben einer Aufnahme
                self.assertEqual(ts.offer('u'), {})
                end = time.time() + 20
                while not ts.progress() and time.time() < end:
                    time.sleep(0.005)
                self.assertTrue(ts.status()['jobs'][0]['pct'])
                time.sleep(1)
                self.assertFalse(done)  # wird gerade abgespielt: noch nicht austauschen
            self.fertig(ts)
            self.assertEqual((done[0][0], ts.state['jobs'], os.path.exists(job['dir'])), ('u', [], False))

    def test_fehler_beim_davorsetzen(self):
        def kaputt(*a):
            raise ValueError('voll')
        with self.gesichert(kaputt) as (ts, job, info, done):
            ts.accept('u')
            self.fertig(ts)
            self.assertEqual((job['tries'], job['urgent'], os.path.exists(job['dir'])), (1, True, True))

    def test_nein_loescht(self):
        with self.gesichert() as (ts, job, info, done):
            ts.discard('u')
            self.assertEqual((ts.state['jobs'], os.path.exists(job['dir']), done), ([], False, []))

    def test_aufnahme_geloescht(self):
        with self.gesichert() as (ts, job, info, done):
            def weg(tvh, u):
                raise ValueError
            with unittest.mock.patch.object(timeshift, 'entry_info', weg):
                for _i in range(9):
                    ts.forget_deleted()
                self.assertTrue(ts.state['jobs'])
                ts.forget_deleted()
            self.assertFalse(ts.state['jobs'])

    def test_abdeckung(self):
        now = time.time()
        ts = timeshift.Timeshift.__new__(timeshift.Timeshift)
        ts.lock, ts.state = threading.RLock(), {'jobs': [{'channel': 'x', 'ev_start': 5}]}
        ts.buffers = lambda: [{'dir': '1', 'epoch': now - 3600, 'from': now - 3600, 'to': now, 'channel': 'c'}]
        self.assertTrue(ts.coverage('c', now - 3000, now - 1000)['full'])
        part = ts.coverage('c', now - 5000, now - 1000)
        self.assertEqual((part['full'], int(part['from']), int(part['to'])), (False, int(now - 3600), int(now - 1000)))
        ts.padding = lambda ch: (300, 900)
        running = ts.coverage('c', now - 3000, now + 1000)
        self.assertEqual(int(running['rec_from']), int(int(now - 3000) - 300))  # mit Vorlauf
        self.assertEqual(int(ts.coverage('c', now - 3500, now + 1000)['rec_from']), int(now - 3600))  # nur teilweise
        self.assertNotIn('rec_from', part)
        self.assertEqual((running['full'], running['start_ok']), (False, True))
        self.assertEqual((ts.coverage('c', now - 9000, now - 3700), ts.coverage('d', now - 3000, now)), ({}, {}))
        self.assertEqual(ts.coverage('x', 5, 50), {'pending': True})

    def test_zeiten(self):
        self.assertEqual(timeshift.times(1000, 3600, 1300, 4000),
                         {'start': 1300, 'stop': 4000, 'start_extra': 5, 'stop_extra': 10})
        self.assertEqual(timeshift.times(1000, 600, 400, 5000),  # der Anfang der Sendung fehlt
                         {'start': 1000, 'stop': 1600, 'start_extra': recordings.NO_EXTRA, 'stop_extra': recordings.NO_EXTRA})


    def test_mitlesen(self):
        """Der Puffer wächst, während daraus gespielt wird – jedes Bild genau einmal, ab dem I-Bild vor der Stelle."""
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as src:
            files = self.buffer(src, 180)
            for f in files[:2]:
                shutil.copy(f, d)
            data = open(files[2], 'rb').read()
            grow = os.path.join(d, os.path.basename(files[2]))
            state = {'n': 0, 'go': True}

            def sleep(_s):  # statt zu warten: die nächsten Bytes schreiben (mitten in einem Satz abgeschnitten)
                if state['n'] >= len(data):
                    state['go'] = False
                with open(grow, 'ab') as f:
                    f.write(data[state['n']:state['n'] + 70001])
                state['n'] += 70001
            with unittest.mock.patch.object(shift.time, 'sleep', sleep):
                got = [p.pts for p in shift.follow(d, 30.1e6, lambda: state['go']) if p.video]
            self.assertEqual(got, [90000 + i * 3600 for i in range(750, 180 * 25)])
            self.assertEqual(shift.kinds_of(files[0]), {2: self.KIND, 3: 8, 4: 8})

    def test_mitlesen_am_ende(self):
        """Eine Stelle nach dem letzten Bild: ab dem letzten I-Bild, nicht warten bis in alle Ewigkeit."""
        with tempfile.TemporaryDirectory() as d:
            self.buffer(d, 60)
            state = {'go': True}
            with unittest.mock.patch.object(shift.time, 'sleep', lambda _s: state.update(go=False)):
                got = [p.pts for p in shift.follow(d, 99e6, lambda: state['go']) if p.video]
            self.assertEqual(got, [90000 + i * 3600 for i in range(1490, 1500)])


class Htsp(unittest.TestCase):
    def test_nachricht(self):
        msg = {'method': 'x', 'n': 300, 'null': 0, 'b': b'\0\1', 'l': [1, 2, 'a'], 'm': {'k': 'ü', 'l': [{'i': 3}]}}
        self.assertEqual(htsp.decode(htsp.encode(msg.items())), msg)

    def test_sendernummer(self):
        self.assertEqual(htsp.channel_id('0eb5d660cba9a5e8a44131b3e45e5ceb'), 0x60d6b50e)
        self.assertEqual(htsp.channel_id('000000ff' + '0' * 24), 0x7f000000)

    def test_eigener_puffer(self):
        """Nur der Ordner, der mit unserer Anmeldung entstand – nicht der eines anderen Zuschauers."""
        with tempfile.TemporaryDirectory() as root:
            def folder(n, epoch, files=2):
                os.mkdir(os.path.join(root, n))
                for i in range(files):
                    fn = os.path.join(root, n, 'tvh-%d' % (i * 60000000 + 76))
                    open(fn, 'wb').close()
                    os.utime(fn, (epoch + i * 60 + 60,) * 2)
            now = time.time()
            folder('1', now - 500)
            sh = shift.Shift(types.SimpleNamespace())
            s = {'root': root, 'before': {'1'}, 'began': now - 100, 'epoch': now - 100, 'dir': None}
            self.assertIsNone(sh.span(s))
            folder('2', now - 60)  # Kodi schaltete kurz danach ein
            self.assertIsNone(sh.span(s))  # erst genommen, dann am Beginn als fremd erkannt
            folder('3', now - 100.4)
            self.assertEqual(sh.span(s)[1], os.path.join(root, '3'))
            other = dict(s, dir=None, before={'1', '2'})
            sh.sessions['x'] = s
            self.assertIsNone(sh.span(other))

    def test_sitzung(self):
        """Umschalten und Schließen beenden den Puffer, derselbe Sender behält ihn; ohne HTSP nur kein Zurückspulen."""
        app = types.SimpleNamespace(cfg={}, timeshift=types.SimpleNamespace(root=lambda: '/x'))
        s, made = shift.Shift(app), []

        def new(uuid):
            sub = types.SimpleNamespace(alive=True)
            sub.close = lambda: setattr(sub, 'alive', False)
            made.append(sub)
            return {'uuid': uuid, 'seen': time.time(), 'plays': 0, 'began': None, 'epoch': None, 'dir': None, 'sub': sub}
        a, b, cid = 'a' * 32, 'b' * 32, 'abcdefgh12'
        with unittest.mock.patch.object(s, 'open', new), unittest.mock.patch.object(s, 'reap', lambda *_a: None):
            self.assertEqual(s.begin(cid, a)['uuid'], a)
            s.begin(cid, a)
            self.assertEqual([x.alive for x in made], [True])
            s.begin(cid, b)
            self.assertEqual([x.alive for x in made], [False, True])
            s.leave(cid)
            self.assertFalse(made[1].alive)
            self.assertEqual(s.status(cid), {'active': False})
            app.cfg['timeshift_player'] = False
            self.assertEqual(s.begin(cid, a), {'active': False})
        app.cfg.clear()
        with unittest.mock.patch.object(s, 'open', side_effect=ConnectionRefusedError), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.begin(cid, a), {'active': False})
        with self.assertRaises(ValueError):
            s.begin('../x', a)


class TimeshiftH264(Timeshift):
    KIND = 9


class Lernen(unittest.TestCase):
    """Aus eigenen Marken lernen (learn.py): gleiche Tonfolge an den Marken finden und anderswo wiedererkennen."""
    N = int(2 * learn.SIDE / learn.STEP) - 1

    def setUp(self):
        import random
        self.rnd = random.Random(7)
        self.jingle = self.noise(100)

    def noise(self, n):
        return [self.rnd.getrandbits(32) for _i in range(n)]

    def with_jingle(self, n, at):
        """Rauschen mit der Tonfolge ab at, ein Achtel der Bits verfälscht."""
        p = self.noise(n)
        for i, x in enumerate(self.jingle):
            p[at + i] = x ^ (self.rnd.getrandbits(32) & self.rnd.getrandbits(32) & self.rnd.getrandbits(32))
        return p

    def items(self, n, deltas=(100, 80, 130, 95)):
        return [{'uuid': str(i % 2), 'delta': deltas[i], 'sound': self.with_jingle(self.N, 100 + 3 * i)} for i in range(n)]

    def test_erkennen(self):
        self.assertIsNone(learn.make_rule(self.items(2)))  # zu wenige Marken
        self.assertIsNone(learn.make_rule([dict(x, sound=self.noise(self.N)) for x in self.items(4)]))  # nichts gemeinsam
        self.assertIsNone(learn.make_rule([dict(x, sound=[0] * self.N) for x in self.items(4)]))  # Stille
        r = learn.make_rule(self.items(4))
        self.assertEqual((len(r['sounds']), r['shift'], r['from'], r['to']), (1, 0, 65, 145))
        at = 1500  # die Marke liegt SIDE s − 100…109 Zeitpunkte nach dem Beginn der Tonfolge
        t = learn.locate(r, self.with_jingle(3000, at), 1000, 1050)
        self.assertAlmostEqual(t, 1000 + at * learn.STEP + learn.SIDE - 104 * learn.STEP, delta=0.4)
        self.assertIsNone(learn.locate(r, self.noise(3000), 1000, 1050))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg fehlt')
    def test_abdruck(self):
        """Dieselbe Stelle, einen halben Rasterschritt versetzt, muss sich gleich lesen – mit jeder ffmpeg-Version."""
        import array
        v, pcm = 0.0, array.array('h')
        for i in range(12 * sound.RATE):
            if i % 1600 == 0:
                tone = [self.rnd.uniform(0.2, 2) for _i in range(4)]
            v = sum(math.sin(i * f) for f in tone) * 5000 + self.rnd.uniform(-900, 900)
            pcm.append(int(v))
        a = learn.packs(sound.prints(sound.spectrum(pcm.tobytes())))
        b = learn.packs(sound.prints(sound.spectrum(pcm[sound.HOP // 2:].tobytes())))
        self.assertLess(min(learn.ones(a[150] ^ x) for x in b[145:155]), learn.MAX_DIFF)
        self.assertGreater(min(learn.ones(a[150] ^ x) for x in b[250:]), learn.MAX_DIFF)

    def test_fester_versatz(self):
        items = [dict(x, sound=self.noise(self.N)) for x in self.items(3, (20.0, 21.5, 19.5))]
        self.assertEqual(learn.make_rule(items)['shift'], 20.0)
        self.assertIsNone(learn.make_rule([dict(x, uuid='a') for x in items]))  # nur eine Aufnahme

    def test_ablauf(self):
        with tempfile.TemporaryDirectory() as d:
            fn = os.path.join(d, 'a.ts')
            open(fn, 'w').close()
            e = {'uuid': 'u', 'filename': fn, 'channelname': 'RTL', 'start': 0, 'stop': 9000}

            class App:
                cfg = {'marks': {}}

                class tvh:
                    entries = staticmethod(lambda: [e])

                class programme:
                    raw = staticmethod(lambda uuid, fn: {'start': 900, 'end': None})
            app = App()
            app.ads = ads.Ads.__new__(ads.Ads)
            app.ads.app, app.ads.lock = app, threading.Lock()
            app.ads.results = {'u': {'duration': 9000, 'ads': [[400, 800], [2000, 2300], [4000, 4300], [6000, 6300], [7500, 7800]]}}
            lr = learn.Learn(app, os.path.join(d, 'g.json'), start=False)
            ends = [2400, 4380, 6430, 7900]  # Marken des Nutzers; an der letzten Pause wird nur gesucht

            def sound(fn, start, dur):
                p = self.noise(int(dur / learn.STEP) - 1)
                for t in ends:
                    i = int((t - 4 - start) / learn.STEP)
                    if 0 <= i < len(p) - 100:
                        p[i:i + 100] = self.jingle
                return p
            with mock.patch.object(learn, 'sound', sound), mock.patch.object(learn, 'entry_info', lambda t, u: e), \
                    mock.patch.object(learn.idle, 'busy', lambda t: None), mock.patch.object(ads, 'DIR', d):
                lr.learn('u', {'start': None, 'end': None, 'ads': [[2000, 2400], [4000, 4380], [6000, 6430]]})
                self.assertEqual(lr.queue, [('apply', 'u')])
                lr.apply('u')
                r = app.ads.results['u']
                self.assertEqual(r['ads'][4], [7500, 7800])  # Erkanntes bleibt daneben erhalten
                self.assertEqual(r['learned']['ads'][0], [400, 800])  # vor der Sendung: nicht anfassen
                for (_a, b), t in zip(r['learned']['ads'][1:], ends):
                    self.assertAlmostEqual(b, t, delta=0.2)
                app.settings = None
                with mock.patch.object(ads.Ads, 'settings', lambda s: {'start': 0, 'end': 5, 'gap': 0}):
                    self.assertAlmostEqual(app.ads.blocks(r)[4][1], 7900, delta=0.2)  # ohne den eingestellten Versatz
                self.assertEqual(learn.Learn(app, os.path.join(d, 'g.json'), start=False).info(), {'RTL': 6})
                lr.forget()
                self.assertNotIn('learned', app.ads.results['u'])
                self.assertEqual(lr.info(), {})


class VorschlagVorrang(unittest.TestCase):
    """„Vorschlag übernehmen“: beim Öffnen vorausgerechnet, Hintergrundarbeit an der Platte wartet so lange."""
    @staticmethod
    def state(p):
        for _i in range(50):  # das Signal wirkt nicht sofort
            with open('/proc/%d/stat' % p.pid) as f:
                s = f.read().rsplit(')', 1)[1].split()[0]
            if s == 'T':
                return s
            time.sleep(0.01)
        return s

    def test_hintergrund_pausiert(self):
        p = subprocess.Popen(['sleep', '30'])
        try:
            with idle.background(p):
                with idle.first():
                    with idle.first():
                        pass
                    self.assertEqual(self.state(p), 'T')
                self.assertNotEqual(self.state(p), 'T')
                idle.HELD.add(p.pid)  # wegen einer Aufnahme angehalten: bleibt es auch
                try:
                    with idle.first():
                        pass
                    self.assertEqual(self.state(p), 'T')
                finally:
                    idle.HELD.discard(p.pid)
                    idle.resume(p.pid)
            with idle.first():
                self.assertNotEqual(self.state(p), 'T')  # nicht mehr angemeldet
        finally:
            p.kill()
            p.wait()

    def test_einmal_rechnen(self):
        calls = []

        def slow(fn, req):
            calls.append(fn)
            time.sleep(0.1)
            return {'ads': req['ads']}
        with tempfile.NamedTemporaryFile() as f, mock.patch.object(marks, 'suggest_keys', slow):
            out = []
            ts = [threading.Thread(target=lambda: out.append(marks.suggest(f.name, {'ads': [[1, 2]]}))) for _i in range(3)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual((len(calls), out), (1, [{'ads': [[1, 2]]}] * 3))
            marks.suggest(f.name, {'ads': [[1, 3]]})
            self.assertEqual(len(calls), 2)

    def test_offene_aufnahme_zuerst(self):
        idx = keyindex.KeyIndex.__new__(keyindex.KeyIndex)
        idx.lock, idx.busy, idx.queue, idx.wake, idx.load = threading.Lock(), set(), [], threading.Event(), lambda fn: None
        for fn, front in (('a', False), ('b', False), ('b', True), ('a', False), ('c', True)):
            idx.build_async(fn, front)
        self.assertEqual(idx.queue, ['c', 'b', 'a'])


class MetadatenDatei(unittest.TestCase):
    """Metadaten zum Download (metafile.py): schreiben, neben der Datei finden, in einer anderen Installation eintragen."""
    def test_hin_und_zurueck(self):
        with tempfile.TemporaryDirectory() as d:
            fn = os.path.join(d, 'Tatort2023.ts')
            with open(fn, 'wb') as f:
                f.write(b'1234')
            e = {'uuid': 'u', 'filename': fn, 'disp_title': 'Tatort', 'disp_subtitle': 'Der Fall', 'channelname': 'Das Erste',
                 'disp_description': 'Krimi.', 'start': 1700000000, 'stop': 1700005400, 'start_real': 1699999670,
                 'stop_real': 1700005400, 'playposition': 12, 'episode_disp': 'Staffel 2.Folge 5', 'copyright_year': 2023,
                 'image': 'imagecache/7', 'fanart_image': 'https://x/y.jpg', 'channel': 'altuuid'}
            created = []

            class FakeTvh:
                @staticmethod
                def call(path, **kw):
                    if path == 'dvr/entry/create':
                        created.append(json.loads(kw['conf']))
                        return {'uuid': 'neu'}
                    return {} if path == 'raw/export' else {'entries': [e]}

            class FakeCutter:
                prep = {}
                prepared = staticmethod(lambda uuid: None)
                plan = staticmethod(lambda uuid, auto: {'want': 3000.4})

            class FakeApp:
                tvh, cutter = FakeTvh(), FakeCutter()
            with mock.patch.object(metafile, 'rec_file', lambda app, uuid: e):
                name, m = metafile.export(FakeApp(), 'u', 'S02E05 - Tatort')
                cut_name, c = metafile.export(FakeApp(), 'u', 'Film.mkv', cut=True)
            self.assertEqual((name, m['name'], m['size']), ('S02E05 - Tatort.json', 'S02E05 - Tatort.ts', 4))
            self.assertEqual((m['start_extra'], m['stop_extra'], m['playposition']), (6, -2, 12))  # 0 = wirklich keiner
            self.assertEqual(m['extra'], {'fanart_image': 'https://x/y.jpg', 'copyright_year': 2023})
            self.assertEqual((c['stop'] - c['start'], c['start_extra'], c['playposition'], c['size']), (3000, -2, 0, 0))
            self.assertTrue(cut_name.endswith('.json') and c['name'].endswith('.ts'))
            new = os.path.join(d, m['name'])  # „andere Installation“: Film und Datei nebeneinander
            os.rename(fn, new)
            self.assertIsNone(metafile.sidecar(new))
            with open(os.path.join(d, name), 'w') as f:
                json.dump(m, f)
            s = metafile.sidecar(new)
            self.assertEqual((s['title'], s['channelname'], s['episode']), ('Tatort', 'Das Erste', 'Season 2.Episode 5'))
            recordings.do_import(FakeTvh(), d, 'ger', dict(s, path=new, extra=dict(s['extra'], files='böse')))
            conf = created[0]
            self.assertEqual((conf['title'], conf['start_extra'], conf['stop_extra'], conf['episode'], conf['copyright_year']),
                             ({'ger': 'Tatort'}, 6, -2, 'Season 2.Episode 5', 2023))
            self.assertEqual(conf['files'], [{'filename': new}])  # nur bekannte Felder

    def test_fremde_dateien(self):
        good = {'format': metafile.FORMAT, 'title': 'A', 'start': 1, 'stop': 2}
        self.assertEqual(metafile.parse(dict(good, start_extra='x', subtitle=5))['subtitle'], '')
        for bad in (None, [], {}, {'title': 'A'}, dict(good, title=''), dict(good, stop=1), dict(good, title={'ger': 'A'})):
            self.assertIsNone(metafile.parse(bad))


class NeustartOhneWaisen(unittest.TestCase):
    def test_kinder_enden_nach_exec(self):
        """Nach einem Neustart per exec enden alte Kindprozesse – auch angehaltene."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = """if 1:
            import os, signal, subprocess, sys
            sys.path.insert(0, %r)
            if len(sys.argv) > 1:
                from tvh_aufnahmen import idle
                print(idle.end_orphans(), [p for p in sys.argv[1:] if os.path.exists('/proc/' + p)])
            else:
                kids = [subprocess.Popen(['sleep', '60']) for _i in range(2)]
                os.kill(kids[1].pid, signal.SIGSTOP)
                os.execv(sys.executable, [sys.executable, '-c', os.environ['CODE']] + [str(k.pid) for k in kids])
            """ % root
        out = subprocess.run([sys.executable, '-c', code], env=dict(os.environ, CODE=code), capture_output=True,
                             text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), '2 []', out.stderr)


class Vorschaubilder(unittest.TestCase):
    """Gespeicherte Vorschaubilder der Zeitleiste (previews.py)."""

    def test_reihenfolge(self):
        o = previews.order(20)
        self.assertEqual(o[:4], [0, 6, 12, 18])
        self.assertEqual(sorted(o), list(range(20)))

    def test_erzeugen_und_lesen(self):
        with tempfile.TemporaryDirectory() as d:
            fn = os.path.join(d, 'a.ts')
            with open(fn, 'w') as f:
                f.write('film')

            class FakeApp:
                cfg = {}
            p = previews.Previews(FakeApp(), d)
            self.assertFalse(p.ready('u', fn))
            previews.build(fn, p.path('u'), p.path('u', '.part'), 95, 2, lambda fn, t: b'' if t == 30 else b'j%d' % t)
            self.assertTrue(p.ready('u', fn))
            state, data = p.read('u', fn)
            self.assertEqual(state, 'done')
            head, rest = data.split(b'\n', 1)
            self.assertEqual(json.loads(head), {'size': 4, 'step': 10, 'n': 9})
            got, o = {}, 0
            while o < len(rest):
                k, n = int.from_bytes(rest[o:o + 4], 'big'), int.from_bytes(rest[o + 4:o + 8], 'big')
                got[k] = rest[o + 8:o + 8 + n]
                o += 8 + n
            self.assertEqual((len(got), got[8], got[3]), (9, b'j80', b''))
            self.assertEqual(p.read('u', fn, 5)[1], data[5:])
            with open(fn, 'a') as f:  # geschnitten: andere Datei
                f.write('x')
            self.assertFalse(p.ready('u', fn))
            FakeApp.cfg = {'previews': False}
            self.assertEqual(p.read('u', fn), ('off', b''))
            p.clean({'u'})
            self.assertTrue(os.path.exists(p.path('u')))
            p.clean(set())
            self.assertFalse(os.path.exists(p.path('u')))
            self.assertTrue(os.path.exists(fn))  # frische fremde Dateien bleiben

    def test_schritt_nach_der_werbesuche(self):
        with tempfile.TemporaryDirectory() as d:
            old = ads.DIR, ads.Ads.run, ads.probe, keyindex.build_async
            ads.DIR, runs, index = d, [], []
            ads.Ads.run = lambda self, uuid, cmd, w, fn, wanted, stage: runs.append((cmd, stage))
            ads.probe = lambda fn: (100.0, 0, 0)
            keyindex.build_async = index.append
            try:
                fn = os.path.join(d, 'a.ts')
                open(fn, 'w').close()

                class FakeApp:
                    cfg = {}
                app = FakeApp()
                app.previews = previews.Previews(app, os.path.join(d, 'v'))
                a = ads.Ads(app)
                work = os.path.join(d, 'arbeit')
                a.finish('u', 0, work, fn)
                self.assertEqual(runs[0][1], 'preview')
                self.assertIn('u', a.results)  # das Ergebnis der Werbesuche steht schon vorher fest
                self.assertEqual(index, [])
                a.after_run('u', 0, work, fn, False, 'preview')
                self.assertEqual(index, [fn])
                app.cfg = {'previews': False}
                a.finish('u', 0, work, fn)
                self.assertEqual((len(runs), len(index)), (1, 2))
            finally:
                ads.DIR, ads.Ads.run, ads.probe, keyindex.build_async = old


class Sendersignal(unittest.TestCase):
    """Beginn/Ende der Sendung aus dem EIT der Aufnahme (programme.py) – mit einer nachgebauten TS-Datei."""

    @staticmethod
    def ts(path, events, seconds=4000, sid=1):
        """Je Sekunde PCR, EIT-Abschnitt (über zwei Pakete, davor einer eines fremden Senders) und Füllpakete;
        events: [(ab Sekunde, Nummer, Beginn UTC)]."""
        def packet(pid, body, start=False, af=b''):
            head = bytes([0x47, (0x40 if start else 0) | pid >> 8, pid & 255, 0x30 if af else 0x10])
            return (head + (bytes([len(af)]) + af if af else b'') + body).ljust(188, b'\xff')

        def eit(sid, nr, start):
            day, rest = divmod(start, 86400)
            hms = [rest // 3600, rest // 60 % 60, rest % 60]
            ev = nr.to_bytes(2, 'big') + (day + 40587).to_bytes(2, 'big') + bytes(
                (x // 10) << 4 | x % 10 for x in hms) + b'\x00\x45\x00\x80\xc8' + bytes(200)
            n = 11 + len(ev) + 4
            return bytes([0x4e, 0xf0 | n >> 8, n & 255]) + sid.to_bytes(2, 'big') + b'\xc1\x00\x01' + bytes(6) + ev + bytes(4)
        pat = b'\x00\x00\xb0\x0d\x00\x01\xc1\x00\x00' + sid.to_bytes(2, 'big') + b'\xe1\x00' + bytes(4)
        fill = packet(0x100, b'') * 20
        with open(path, 'wb') as f:
            for t in range(seconds):
                _ab, nr, start = [e for e in events if e[0] <= t][-1]
                clock = (t + 95400) * 90000 % 2 ** 33  # läuft unterwegs über
                f.write(packet(0, pat, True))
                f.write(packet(0x100, b'', af=b'\x10' + (clock << 15).to_bytes(6, 'big')))
                for s in (eit(77, 9, start), eit(sid, nr, start)):
                    f.write(packet(0x12, b'\x00' + s[:183], True) + packet(0x12, s[183:]))
                f.write(fill)

    def test_wechsel(self):
        base = 1790000000
        ev = [(0, 5, base - 3000), (1118, 6, base), (3330, 7, base + 1800)]
        old = programme.READ_MAX, programme.CHUNK, programme.EXACT
        programme.READ_MAX, programme.CHUNK, programme.EXACT = 188 * 200, 188 * 60, 188 * 13
        try:
            with tempfile.TemporaryDirectory() as d:
                fn = os.path.join(d, 'a.ts')
                self.ts(fn, ev, sid=11110)
                r = programme.find(fn, base, 4000)
                self.assertAlmostEqual(r['start'], 1118, delta=2)
                self.assertAlmostEqual(r['end'], 3330, delta=2)
                self.assertIsNone(programme.find(fn, base + 9000, 4000))  # andere Sendung
                self.ts(fn, [(0, 6, base)])  # läuft von Anfang bis Ende
                self.assertEqual(programme.find(fn, base, 4000), {'start': None, 'end': None})
                with open(fn, 'wb') as f:  # ohne EIT (geschnitten)
                    f.write(b'\x47\x01\x00\x10'.ljust(188, b'\xff') * 5000)
                self.assertIsNone(programme.find(fn, base, 4000))
        finally:
            programme.READ_MAX, programme.CHUNK, programme.EXACT = old

    def test_mit_vorlauf_verbinden(self):
        pad = {'start': 302, 'end': 3002}
        f = marks.with_signal
        self.assertEqual(f(pad, None, 2700, 3900), pad)
        self.assertEqual(f(pad, {'start': 718, 'end': 3330}, 2400, 3900), {'start': 718, 'end': 3330})
        # Signal schaltet zu früh weiter: frühestens nach der Länge laut EPG
        self.assertEqual(f(pad, {'start': 863, 'end': 3350}, 2700, 3900)['end'], 3563)
        self.assertIsNone(f(pad, {'start': 863, 'end': 3350}, 2700, 3420)['end'])  # Datei endet vorher
        self.assertEqual(f(pad, {'start': None, 'end': None}, 2700, 3900), {'start': 302, 'end': None})
        self.assertEqual(f(pad, {'start': None, 'end': 2900}, 2700, 3900), {'start': 302, 'end': 3002})

    def test_zwischenspeicher(self):
        old, calls = programme.find, []
        programme.find = lambda *a: calls.append(1) or {'start': 5, 'end': None}
        try:
            with tempfile.TemporaryDirectory() as d:
                fn, path = os.path.join(d, 'a.ts'), os.path.join(d, 'x', 's.json')
                open(fn, 'w').close()
                p = programme.Programme(None, path)
                self.assertIs(p.cached('u', fn), False)
                p.get('u', {'filename': fn}, 100)
                p = programme.Programme(None, path)  # gespeichert
                self.assertEqual(p.get('u', {'filename': fn}, 100), {'start': 5, 'end': None})
                self.assertEqual(len(calls), 1)
                with open(fn, 'w') as f:  # andere Fassung der Datei
                    f.write('neu')
                self.assertIs(p.cached('u', fn), False)
        finally:
            programme.find = old


class DownloadOhneWerbung(unittest.TestCase):
    """Ohne eigene Marken: Download nach erkannter Werbung und Vor-/Nachlauf (marks.auto_marks)."""

    def test_auto_marks(self):
        old = marks.rec_file, marks.probe, marks.suggest_keys
        e = {'filename': '/x.ts', 'start': 1000, 'stop': 4600, 'start_real': 100, 'stop_real': 5500}

        class FakeAds:
            results = {'u': {'ads': [[1200, 1500]]}, 'leer': {'ads': []}, 'geschnitten': {'ads': [], 'cut': True}}

            @staticmethod
            def blocks(r):
                return r['ads']

        class FakeMarks:
            @staticmethod
            def get(uuid):
                return {'ads': [[1, 2]]} if uuid == 'eigene' else None

        class FakeApp:
            ads = FakeAds()
            marks = FakeMarks()
        try:
            marks.rec_file = lambda app, uuid: e
            marks.probe = lambda fn: (5370.0, 0, 0)
            marks.suggest_keys = lambda fn, req: {'start': req['start'], 'end': req['end'], 'ads': req['ads']}
            m = marks.auto_marks(FakeApp(), 'u')
            self.assertEqual(m['ads'], [[1200, 1500]])
            self.assertEqual((m['start'], m['end']), (870, 4470))  # Vorlauf 900 s minus 30 s Aufwärmzeit
            self.assertIsNone(marks.auto_marks(FakeApp(), 'eigene'))  # eigene Marken gehen vor
            m = marks.auto_marks(FakeApp(), 'leer')  # nur Vor-/Nachlauf
            self.assertEqual((m['ads'], m['start']), ([], 870))
            e.update(start_real=1000, stop_real=4600)  # kein Vor-/Nachlauf, keine Werbung
            marks.probe = lambda fn: (3600.0, 0, 0)
            self.assertIsNone(marks.auto_marks(FakeApp(), 'leer'))
        finally:
            marks.rec_file, marks.probe, marks.suggest_keys = old


class DownloadAutomatischVorbereitet(unittest.TestCase):
    def test_prepared_ohne_eigene_marken(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'u.ts')
            open(path, 'w').close()
            saved = {}

            class FakeMarks:
                @staticmethod
                def get(uuid):
                    return saved.get(uuid)

            class FakeApp:
                marks = FakeMarks()
            c = cutter.Cutter.__new__(cutter.Cutter)
            c.app = FakeApp()
            c.prep = {'u': {'key': '{}', 'state': 'ready', 'path': path, 'auto': True, 'at': 0}}
            self.assertEqual(c.prepared('u'), path)  # automatisch erzeugt, keine eigenen Marken
            with self.assertRaises(ValueError):
                c.apply('u', False)  # Original ersetzen nur mit eigenen Marken
            saved['u'] = {'ads': [[1, 2]]}
            self.assertIsNone(c.prepared('u'))  # inzwischen eigene Marken: passt nicht mehr


class LogoPruefung(unittest.TestCase):
    """logo.py: Werbeblöcke, in denen das Senderlogo zu sehen ist, sind Fehlalarme."""

    @staticmethod
    def leser(with_logo):
        """Verrauschte Bilder, je Zeit anders; oben links ein Rahmen als Logo – in echter Werbung (1000–1300) nicht."""
        import random

        def read(fn, t):
            rnd = random.Random(t)
            img = bytearray(rnd.randbytes(logo.W * logo.H))
            for i, v in enumerate(img):
                img[i] = 60 + v % 8
            if with_logo(t):
                for y in range(20, 45):
                    for x in range(40, 90):
                        if y < 24 or y > 40 or x < 44 or x > 85:
                            img[y * logo.W + x] = 220
            return bytes(img)
        return read

    def test_fehlalarm(self):
        ads_, dropped, shares = logo.check('x.ts', 3600, [[1000, 1300], [2000, 2060]],
                                           self.leser(lambda t: not 1000 <= t <= 1300))
        self.assertEqual((ads_, shares), ([[1000, 1300]], [0, 1]))
        self.assertEqual(dropped, [{'start': 2000, 'end': 2060, 'share': 1}])

    def test_ohne_logo_unveraendert(self):
        blocks = [[1000, 1300]]
        self.assertEqual(logo.check('x.ts', 3600, blocks, self.leser(lambda t: False)), (blocks, [], None))
        self.assertEqual(logo.check('x.ts', 3600, blocks, lambda fn, t: None), (blocks, [], None))

    def test_verteilt(self):
        for hits, want in (([1] * 6 + [0] * 6, False), ([0] * 12, False), ([1] + [0] * 11, False), ([], False),
                           ([1, 0, 1, 1, 0, 1, 0, 0], True), ([1, 1, 0, 0, 0, 0, 1, 1], False)):
            self.assertEqual(logo.false_alarm(hits), want, hits)

    def test_ablauf(self):
        """comskip → Logo → Wiederholung; bleibt kein Block übrig, gleich zum Ergebnis."""
        a = ads.Ads.__new__(ads.Ads)
        runs, done = [], []
        a.run = lambda uuid, cmd, work, fn, wanted, stage: runs.append((stage, cmd[-1]))
        a.finish = lambda uuid, code, work, fn, retried=False: done.append(code)
        a.programme = lambda uuid, fn: []
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'x.edl'), 'w') as f:
                f.write('100 200 0\n500 800 0\n')
            a.after_run('u', 0, d, 'x.ts', False, None)
            a.after_run('u', 1, d, 'x.ts', False, 'logo')  # gescheitert: alle Blöcke
            for keep in ([[100, 200]], []):
                with open(os.path.join(d, 'logo.json'), 'w') as f:
                    json.dump({'ads': keep}, f)
                a.after_run('u', 0, d, 'x.ts', False, 'logo')
        self.assertEqual((runs, done), ([('logo', '500.0:800.0'), ('repeat', '500.0:800.0'), ('repeat', '100:200')], [0]))


class NochAufSendung(unittest.TestCase):
    """onair.py: abgeschaltete Sender, die nur noch dem Namen nach geführt werden."""
    @staticmethod
    def pat(tsid, sids, version=1, part=0, last=0, current=1):
        body = b''.join(bytes([s >> 8, s & 255, 0xe1, 0]) for s in sids)
        n = len(body) + 9
        sec = bytes([0, 0xb0 | n >> 8, n & 255, tsid >> 8, tsid & 255, 0xc0 | version << 1 | current, part, last]) + body + b'CRC_'
        data, out, first = b'\0' + sec, b'', True
        while data:
            out += (bytes([0x47, 0x40 if first else 0, 0, 0x10]) + data[:184]).ljust(188, b'\xff')
            data, first = data[184:], False
        return out

    def test_programmliste(self):
        many = list(range(100, 160))  # über mehrere Pakete
        p = onair.Pat(7)
        self.assertIsNone(p.feed(self.pat(6, [1, 2]) + self.pat(7, [3], current=0)))  # fremd, erst angekündigt
        data = b'xx' + self.pat(7, [0] + many, last=1)
        self.assertIsNone(p.feed(data[:300]))
        self.assertIsNone(p.feed(data[300:]))  # Teil 2 fehlt noch
        self.assertEqual(p.feed(self.pat(7, [900], part=1, last=1)), set(many) | {900})
        self.assertEqual(onair.Pat(7).feed(self.pat(7, [0])), set())  # leer: nichts mehr auf Sendung

    def test_suchlauf(self):
        now = int(time.time())
        svc = lambda u, mux, sid: {'uuid': u, 'multiplex_uuid': mux, 'sid': sid, 'enabled': True, 'auto': 0,  # noqa: E731
                                   'last_seen': now, 'svcname': u, 'channel': ['c' + u]}
        lists = {'mpegts/service/grid': [svc('weg', 'm1', 1), svc('da', 'm2', 2), svc('unklar', 'm3', 3)],
                 'channel/grid': [{'uuid': 'c' + u, 'name': u, 'number': n, 'services': [u], 'enabled': True}
                                  for n, u in enumerate(('weg', 'da', 'unklar'))],
                 'mpegts/mux/grid': [{'uuid': 'm%d' % i, 'name': 'M%d' % i, 'tsid': i, 'scan_result': 1, 'enabled': 1,
                                      'scan_last': now} for i in (1, 2, 3)]}
        tvh = types.SimpleNamespace(call=lambda path, **k: {'entries': lists.get(path, [])})
        sent = {'m1': set(), 'm2': {2}, 'm3': None}  # m3: kein Tuner frei

        def result():
            end = time.time() + 10
            scan.scan_result(tvh)
            while onair.STATE['running'] and time.time() < end:
                time.sleep(0.01)
            r = scan.scan_result(tvh)
            return [(d['name'], d['gone']) for d in r['dead']], r['status']['onair']['skipped']
        with tempfile.TemporaryDirectory() as d, \
                unittest.mock.patch.object(onair, 'FILE', os.path.join(d, 'pat.json')), \
                unittest.mock.patch.dict(onair.STATE, {'t0': 0, 'at': 0, 'running': False, 'muxes': {}, 'skipped': {}}), \
                unittest.mock.patch.object(scan, 'scan_started', lambda: now - 100), \
                unittest.mock.patch.object(onair, 'read_pat', lambda tvh, m: sent[m['uuid']]):
            self.assertEqual(result(), ([('weg', True)], ['M3']))
            sent.update(m1={1}, m3={3})
            self.assertEqual(result(), ([('weg', True)], ['M3']))  # nicht sofort noch einmal
            onair.STATE['at'] = 0
            self.assertEqual(result(), ([('weg', True)], []))  # nur das Übersprungene nachgeholt
            self.assertTrue(os.path.exists(onair.FILE))
            self.assertEqual([d['keep'] for d in scan.scan_result(tvh, ['cweg'])['dead']], [True])

    def test_geloescht_nicht_neu(self):
        """Abgeschalteter Sender, schon gelöscht, auf einem Transponder ohne eigene Sender: nicht wieder „neu“ –
        auch verdeckt er keinen gleichnamigen, der wirklich sendet."""
        now = int(time.time())
        svc = lambda u, mux, sid, n: {'uuid': u, 'multiplex_uuid': mux, 'sid': sid, 'enabled': True, 'auto': 0,  # noqa: E731
                                      'last_seen': now, 'svcname': n, 'dvb_servicetype': 1}
        lists = {'mpegts/service/grid': [svc('weg', 'm1', 1, 'DYN'), svc('xalt', 'm1', 2, 'Xplore'), svc('xneu', 'm2', 3, 'Xplore')],
                 'mpegts/mux/grid': [{'uuid': 'm%d' % i, 'name': 'M%d' % i, 'onid': 1, 'tsid': i, 'scan_result': 1,
                                      'enabled': 1, 'scan_last': now} for i in (1, 2)]}
        streams = {'streams': [{'type': 'H264', 'height': 576}, {'type': 'AC3', 'language': 'deu'}]}
        tvh = types.SimpleNamespace(call=lambda path, **k: streams if path == 'service/streams' else
                                    {'entries': lists.get(path, [])})
        with tempfile.TemporaryDirectory() as d, \
                unittest.mock.patch.object(onair, 'FILE', os.path.join(d, 'pat.json')), \
                unittest.mock.patch.dict(onair.STATE, {'t0': 0, 'at': 0, 'running': False, 'muxes': {}, 'skipped': {}}), \
                unittest.mock.patch.dict(scan.CACHE, clear=True), \
                unittest.mock.patch.object(scan, 'scan_started', lambda: now - 100), \
                unittest.mock.patch.object(onair, 'read_pat', lambda tvh, m: {'m1': set(), 'm2': {3}}[m['uuid']]):
            scan.scan_result(tvh)
            end = time.time() + 10
            while onair.STATE['running'] and time.time() < end:
                time.sleep(0.01)
            self.assertEqual([i['uuid'] for i in scan.scan_result(tvh)['items']], ['xneu'])

    def test_lesen(self):
        """Gewicht über dem EPG-Abruf (4), aber unter Fernsehen (100); ohne Tuner: nicht geprüft."""
        urls = []

        def opened(url, timeout):
            urls.append(url)
            if 'frei' not in url:
                raise OSError('No free adapter')
            r = unittest.mock.MagicMock()
            r.__enter__.return_value.read1 = lambda n: self.pat(7, [5])
            return r
        tvh = types.SimpleNamespace(url='http://x', opener=types.SimpleNamespace(open=opened))
        self.assertEqual(onair.read_pat(tvh, {'uuid': 'frei', 'tsid': 7}), {5})
        self.assertIsNone(onair.read_pat(tvh, {'uuid': 'belegt', 'tsid': 7}))
        self.assertTrue(4 < int(urls[0].rsplit('weight=', 1)[1]) < 100)

    def test_nicht_mehr_melden(self):
        a, b = 'a' * 32, 'b' * 32
        app = types.SimpleNamespace(cfg={'scan_keep': ['c' * 32]}, tvh=types.SimpleNamespace(
            call=lambda path, **k: {'entries': [{'uuid': a}, {'uuid': b}]}))
        app.change = lambda **k: app.cfg.update(k)
        scan.scan_keep(app, a, True)
        scan.scan_keep(app, b, True)
        self.assertEqual(app.cfg['scan_keep'], [a, b])  # der gelöschte Sender c fällt heraus
        scan.scan_keep(app, a, False)
        self.assertEqual(app.cfg['scan_keep'], [b])
        with self.assertRaises(ValueError):
            scan.scan_keep(app, 'x', True)


class WiederholungTon(unittest.TestCase):
    def test_ton(self):
        import random
        rnd = random.Random(3)
        film = [rnd.getrandbits(32) for _ in range(int(400 / repeats.STEP))]
        shift = int(250 / repeats.STEP)
        for i in range(int(90 / repeats.STEP), int(130 / repeats.STEP)):  # 90–130 s kommt nach 250 s noch einmal
            film[i + shift] = film[i] ^ (1 << rnd.randrange(32))

        def sound(fn, start, dur):
            i = int(max(0, start) / repeats.STEP)
            return film[i:i + int(dur / repeats.STEP)]
        with unittest.mock.patch.object(repeats, 'sound', sound):
            for off in (0, 4, -6):  # die Bilder lagen um off daneben
                share, d = repeats.heard('x', 110, 360 + off, 30)
                self.assertLess(share, 0.05)
                self.assertAlmostEqual(d, -off, delta=0.1)
            self.assertGreater(repeats.heard('x', 50, 200, 30)[0], repeats.SOUND_DIFF)
        for still in ([], [0] * 10000):
            with unittest.mock.patch.object(repeats, 'sound', lambda fn, start, dur: still[:int(dur / repeats.STEP)]):
                self.assertIsNone(repeats.heard('x', 110, 360, 30))


class Wiederholung(unittest.TestCase):
    """repeats.py: nach der Werbung Wiederholtes finden und den Block bis dorthin verlängern."""

    def setUp(self):
        self.ton = (0.05, 0.0)  # derselbe Ton an derselben Stelle
        p = unittest.mock.patch.object(repeats, 'heard', lambda *a: self.ton)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def bilder(n, seed):
        import random
        rnd = random.Random(seed)
        return [repeats.fingerprint(bytes(rnd.randrange(256) for _ in range(repeats.W * repeats.H))) for _ in range(n)]

    def leser(self, before, after):
        def read(fn, start, dur, fps=repeats.FPS, keys_only=True):
            if not keys_only:
                return []  # Feinabstimmung: ohne Bilder bleibt die Stelle
            return before if dur != repeats.AFTER else after
        return read

    def test_wiederholung(self):
        vor = self.bilder(600, 1)
        # nach dem Block: 3 s Schwarz, dann die letzten 20 s von davor, dann Neues
        nach = [None] * 6 + vor[-40:] + self.bilder(254, 2)
        ads, notes = repeats.extend('x.ts', [[1000, 1300]], self.leser(vor, nach))
        # Mitte der Doppelung: Original 980–1000 (vor = 700–1000 s), Wiederholung 1303–1323 → Schnitt 990 … 1313
        self.assertEqual(ads, [[990.0, 1313.0]])
        self.assertEqual((notes[0]['from'], notes[0]['len'], notes[0]['at'], notes[0]['src']),
                         ([1000, 1300], 20.0, 1303.0, 980.0))

    def test_gleiche_bilder_anderer_ton(self):
        """Interview mit fester Kamera: dieselben Bilder, aber es wird etwas anderes gesprochen."""
        vor = self.bilder(600, 1)
        read = self.leser(vor, vor[-40:] + self.bilder(260, 2))
        for ton in ((0.46, 0.0), None):  # anderer Ton, nicht vergleichbar
            self.ton = ton
            self.assertEqual(repeats.extend('x.ts', [[1000, 1300]], read), ([[1000, 1300]], []))
        self.ton = (0.1, 1.5)  # der Ton kennt die Stelle genauer als stehende Bilder
        self.assertEqual(repeats.extend('x.ts', [[1000, 1300]], read)[0], [[990.0, 1311.5]])

    def test_aussetzer_und_versatz(self):
        """Einzelne andere Bilder (Einblendung, Szenenwechsel) und ein Bild Versatz unterbrechen nicht."""
        vor = self.bilder(600, 1)
        teil = vor[-80:]  # 40 s
        nach = teil[:20] + self.bilder(2, 5) + teil[22:50] + teil[51:] + self.bilder(221, 2)  # 2 fremde, 1 fehlt
        ads, notes = repeats.extend('x.ts', [[1000, 1300]], self.leser(vor, nach))
        self.assertAlmostEqual(notes[0]['len'], 39.5)
        self.assertTrue(975 <= ads[0][0] <= 985 and 1315 <= ads[0][1] <= 1325)
        self.assertAlmostEqual(ads[0][1] - 1300 - (ads[0][0] - 960), 0, delta=1)  # gleiches Bild an beiden Enden

    def test_keine_oder_kurze(self):
        vor = self.bilder(600, 1)
        kurz = vor[-8:] + self.bilder(292, 3)  # 4 s gleich – etwa ein Senderjingle
        self.assertEqual(repeats.extend('x.ts', [[1000, 1300]], self.leser(vor, kurz))[1], [])
        self.assertEqual(repeats.extend('x.ts', [[1000, 1300]], self.leser(vor, self.bilder(300, 4)))[1], [])

    def test_nicht_am_anfang_und_nicht_ueber_den_naechsten(self):
        vor = self.bilder(600, 1)
        nach = vor[-40:] + self.bilder(260, 2)
        read = self.leser(vor, nach)
        self.assertEqual(repeats.extend('x.ts', [[50, 400]], read)[1], [])  # Vorlauf
        self.assertEqual(repeats.extend('x.ts', [[373, 801]], read, lo=900)[1], [])  # vor Beginn der Sendung
        self.assertEqual(repeats.extend('x.ts', [[5000, 5300]], read, lo=900, hi=4800)[1], [])  # Nachlauf
        self.assertEqual(len(repeats.extend('x.ts', [[1000, 1300]], read, lo=900, hi=4800)[1]), 1)
        ads, _ = repeats.extend('x.ts', [[1000, 1300], [1305, 1500]], read)
        self.assertEqual(ads[0][1], 1305)  # endet am nächsten Block

    def test_ergebnis_uebernommen(self):
        with tempfile.TemporaryDirectory() as d:
            old_dir = ads.DIR
            ads.DIR = d
            try:
                work = os.path.join(d, 'arbeit')
                os.makedirs(work)
                with open(os.path.join(work, 'x.edl'), 'w') as f:
                    f.write('100.0 400.0 0\n')
                with open(os.path.join(work, 'repeats.json'), 'w') as f:
                    json.dump({'ads': [[100.0, 430.0]], 'repeats': [{'block': 0, 'from': 400.0, 'end': 430.0,
                                                                     'len': 25.0, 'at': 405.0}]}, f)

                class FakeApp:
                    cfg = {'ads_mode': 'manual'}
                    tvh = None
                a = ads.Ads(FakeApp())
                a.finish('u', 0, work, os.path.join(d, 'gibtsnicht.ts'))
                r = a.summary()['results']['u']
                self.assertEqual((r['ads'], r['repeats'][0]['end']), ([[100.0, 430.0]], 430.0))
            finally:
                ads.DIR = old_dir

    def test_feinabstimmung(self):
        """Die Wiederholung liegt 0,7 s später als die grobe Suche meint: refine gleicht das aus."""
        bild = self.bilder(80, 7)  # 8 s mit 10 Bildern je Sekunde

        def read(fn, start, dur, fps, keys_only):
            k = int(round((start - 100) * 10)) if fn == 'o' else int(round((start - 500 - 0.7) * 10))
            return [bild[x] if 0 <= x < len(bild) else None for x in range(k, k + int(dur * 10))]
        e, cost = repeats.refine('o', 104.0, 504.0, lambda fn, s, d, f, k: read('o' if s < 300 else 'w', s, d, f, k))
        self.assertAlmostEqual(e, 504.7)
        self.assertLess(cost, 0.01)
        fremd = self.bilder(80, 8)  # an der zweiten Stelle etwas ganz anderes
        _, cost = repeats.refine('o', 104.0, 504.0, lambda fn, s, d, f, k: read('o', s, d, f, k) if s < 300 else fremd[:60])
        self.assertGreater(cost, repeats.FINE_MAD)

    def test_original_vor_dem_vorigen_block(self):
        vor = self.bilder(600, 1)  # 700–1000 s
        nach = vor[100:140] + self.bilder(260, 2)  # wiederholt 750–770 s
        read = self.leser(vor, nach)
        # voriger Block beginnt direkt nach dem Original (772): eine lange Pause → über beide Blöcke
        ads, notes = repeats.extend('x.ts', [[772, 820], [1000, 1300]], read)  # (kurzer Block: selbst nicht geprüft)
        self.assertEqual(ads[0], [772, 820])
        self.assertEqual(ads[1], [760.0, 1310.0])
        # dazwischen echte Sendung (voriger Block erst ab 900): nichts ändern
        ads, notes = repeats.extend('x.ts', [[900, 940], [1000, 1300]], read)
        self.assertEqual((ads[1], notes), ([1000, 1300], []))

    def test_einfarbig_zaehlt_nicht(self):
        self.assertIsNone(repeats.fingerprint(bytes([16]) * (repeats.W * repeats.H)))


class WerbungWarteschlange(unittest.TestCase):
    """Auf Wunsch eingereihte Werbesuchen: die gerade laufende geht bei einem Neustart nicht verloren."""
    def test_laufende_bleibt_bis_zum_ergebnis(self):
        with tempfile.TemporaryDirectory() as d:
            old_dir = ads.DIR
            ads.DIR = d
            try:
                rec = os.path.join(d, 'a.ts')
                open(rec, 'w').close()

                class FakeTvh:
                    @staticmethod
                    def call(path, **kw):
                        return {'entries': [{'uuid': u, 'filename': rec} for u in ('a', 'b')]}

                class FakeApp:
                    cfg = {'ads_mode': 'manual'}
                    tvh = FakeTvh()
                a = ads.Ads(FakeApp())
                a.request('a')
                a.request('b')
                self.assertEqual(a.next()[0], 'a')  # comskip würde jetzt „a“ untersuchen
                with open(os.path.join(d, 'wanted.json')) as f:
                    self.assertEqual(json.load(f), ['a', 'b'])  # „a“ bleibt drin – Neustart = von vorn
                self.assertEqual(ads.Ads(FakeApp()).wanted, ['a', 'b'])
                a.finish('a', 0, os.path.join(d, 'gibtsnicht'), rec)
                with open(os.path.join(d, 'wanted.json')) as f:
                    self.assertEqual(json.load(f), ['b'])
            finally:
                ads.DIR = old_dir

    def test_anhalten_waehrend_aufnahme(self):
        """Während Aufnahme/Wiedergabe wird comskip angehalten (SIGSTOP) und danach fortgesetzt; neu begonnen wird
        nur im Leerlauf."""
        def state(p):
            with open('/proc/%d/stat' % p.pid) as f:
                return f.read().rsplit(')', 1)[1].split()[0]
        with tempfile.TemporaryDirectory() as d:
            old_dir = ads.DIR
            ads.DIR = d
            p = subprocess.Popen(['sleep', '60'])
            try:
                class FakeApp:
                    cfg = {'ads_mode': 'auto'}
                    tvh = None
                a = ads.Ads(FakeApp())
                a.available = lambda: True
                a.proc = ('u', p, d, os.path.join(d, 'x.ts'), False, None)
                a.stage_at = a.started = time.time() - 100
                a.busy = lambda: 'rec'
                a.step()
                time.sleep(0.2)
                self.assertEqual(state(p), 'T')
                self.assertEqual(a.active()['paused'], 'rec')
                a.paused = ('rec', a.paused[1] - 50)  # 50 s angehalten
                a.busy = lambda: None
                a.step()
                time.sleep(0.2)
                self.assertNotEqual(state(p), 'T')
                self.assertIsNone(a.active()['paused'])
                self.assertAlmostEqual(time.time() - a.stage_at, 50, delta=2)  # angehaltene Zeit zählt nicht
                a.busy = lambda: 'play'
                a.step()
                a.stop()  # angehalten beenden: muss trotzdem enden
                self.assertEqual(p.wait(timeout=5), -15)
                a.next = lambda: self.fail('darf während Wiedergabe nicht beginnen')
                a.step()
            finally:
                if p.poll() is None:
                    p.kill()
                ads.DIR = old_dir

    def test_geschnittene_nicht_unter_fertigen(self):
        """Beim Schneiden neu angelegter Eintrag fehlt in grid_finished: auf Wunsch trotzdem untersuchen."""
        with tempfile.TemporaryDirectory() as d:
            old_dir = ads.DIR
            ads.DIR = d
            try:
                rec = os.path.join(d, 'neu.ts')
                open(rec, 'w').close()

                class FakeTvh:
                    @staticmethod
                    def call(path, **kw):
                        if path == 'idnode/load':
                            return {'entries': [{'params': [{'id': 'filename', 'value': rec}]}]
                                    if kw.get('uuid') == 'neu' else []}
                        return {'entries': []}

                class FakeApp:
                    cfg = {'ads_mode': 'manual'}
                    tvh = FakeTvh()
                a = ads.Ads(FakeApp())
                a.cut_done('neu', 3000)
                a.request('neu')
                self.assertEqual(a.next(), ('neu', rec, True))
                a.request('weg')
                a.current = None
                self.assertEqual(a.next(), (None, None, False))
                self.assertIn('weg', a.summary()['results']['weg']['error'])  # nicht still verschwunden
            finally:
                ads.DIR = old_dir

    def test_absturz_zweiter_versuch_ohne_ac3(self):
        """comskip stürzt ab (Signal 11): Kopie nur mit Bild und Nicht-AC3-Ton, darauf zweiter Versuch."""
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_run, old_fa = ads.DIR, ads.Ads.run, ads.fallback_audio
            ads.DIR = d
            try:
                rec = os.path.join(d, 'film.ts')
                with open(rec, 'w') as f:
                    f.write('x')
                work = os.path.join(d, 'arbeit')
                os.makedirs(work)
                runs = []

                class FakeApp:
                    cfg = {'ads_mode': 'manual'}
                a = ads.Ads(FakeApp())
                a.programme = lambda uuid, fn: ['--sendung=5:']
                ads.Ads.run = lambda self, uuid, cmd, w, fn, wanted, stage: runs.append((cmd, stage))
                ads.fallback_audio = lambda fn: 1
                a.after_run('u', -11, work, rec, True, None)
                self.assertEqual(runs[-1][1], 'remux')
                self.assertIn('0:1', runs[-1][0])  # MP2-Spur statt AC3
                a.after_run('u', 0, work, rec, True, 'remux')
                self.assertEqual(runs[-1][1], 'retry')
                self.assertEqual(runs[-1][0][-1], os.path.join(work, 'kopie.ts'))
                with open(os.path.join(work, 'x.edl'), 'w') as f:
                    f.write('10.0 200.0 0\n')
                a.after_run('u', 0, work, rec, True, 'retry')
                self.assertEqual(runs[-1][1], 'logo')  # danach Logo prüfen und Wiederholungen suchen – im Original
                self.assertIn(rec, runs[-1][0])
                a.after_run('u', 0, work, rec, True, 'logo')
                self.assertEqual(runs[-1][1], 'repeat')
                self.assertIn(rec, runs[-1][0])
                self.assertIn('10.0:200.0', runs[-1][0])
                a.after_run('u', 1, work, rec, True, 'repeat')  # gescheitert: EDL gilt wie sie ist
                self.assertEqual(a.results['u']['ads'], [[10.0, 200.0]])
                self.assertNotIn('error', a.results['u'])
                self.assertEqual(len(runs), 4)
            finally:
                ads.DIR, ads.Ads.run, ads.fallback_audio = old_dir, old_run, old_fa


class FavoritenMeldungen(unittest.TestCase):
    """Programmänderungen von TVHeadend: nur Geändertes abgleichen, komplett nur im Rückfall."""
    def test_meldungen_auswerten(self):
        got, resets = [], []
        ev = tvh_events.TvhEvents(None, start=False)
        ev.on_epg_change(lambda c, d: got.append((sorted(c), sorted(d))))
        ev.on_epg_reset(lambda: resets.append(1))
        ev.handle({'boxid': 'a', 'messages': []})
        ev.handle({'boxid': 'a', 'messages': [{'notificationClass': 'epg', 'create': [5], 'update': ['7', 9],
                                               'delete': [9, 11]}, {'notificationClass': 'diskspaceUpdate'}]})
        self.assertEqual(got, [([5, 7], [9, 11])])
        self.assertEqual(len(resets), 1)  # erstes Postfach
        ev.handle({'boxid': 'b', 'messages': []})  # TVHeadend neu gestartet
        self.assertEqual(len(resets), 2)

    def make(self, events):
        now = time.time()
        store = {e['eventId']: dict(e, channelUuid='c', start=now + 600, stop=now + 3600) for e in events}

        class FakeTvh:
            grid = 0

            def call(self, path, **kw):
                if path == 'epg/events/grid':
                    self.grid += 1
                    return {'entries': list(store.values())}
                if path == 'epg/events/load':
                    return {'entries': [store[i] for i in json.loads(kw['eventId']) if i in store]}
                return {'entries': []}

        class FakeEvents:
            alive = True

        class FakeApp:
            cfg = {'favorites': {'cats': [], 'items': [{'id': 'f1', 'term': 'Tatort', 'fulltext': False, 'notify': True},
                                                       {'id': 'f2', 'term': 'Simpsons', 'fulltext': False}]}}
            tvh, events = FakeTvh(), FakeEvents()
        fav = favorites.Favorites(FakeApp())
        return fav, store

    def ids(self, fav, i):
        return [e['eventId'] for e in fav.matches(fav.data['items'][i])]

    def test_nur_geaenderte(self):
        fav, store = self.make([{'eventId': 1, 'title': 'Tatort'}, {'eventId': 2, 'title': 'Die Simpsons'},
                                {'eventId': 3, 'title': 'Nachrichten'}])
        fav.warm()
        self.assertEqual((self.ids(fav, 0), self.ids(fav, 1), fav.app.tvh.grid), ([1], [2], 1))
        now = time.time()
        store[3]['title'] = 'Tatort: Neu'  # trifft jetzt
        store[4] = {'eventId': 4, 'title': 'Tatort', 'channelUuid': 'c', 'start': now + 900, 'stop': now + 4000}
        store[1]['title'] = 'Polizeiruf'  # trifft nicht mehr
        del store[2]
        fav.note_changes({1, 3, 4}, {2})
        self.assertTrue(fav.apply_pending())  # neue Treffer bei einem Favoriten mit Benachrichtigung
        self.assertEqual((self.ids(fav, 0), self.ids(fav, 1)), ([3, 4], []))
        self.assertEqual(fav.app.tvh.grid, 1)  # kein kompletter Abruf
        fav.loaded = fav.loaded - 7200  # Takt abgelaufen – mit Meldungen egal
        fav.warm()
        self.assertEqual(fav.app.tvh.grid, 1)
        fav.note_changes({1}, set())
        self.assertFalse(fav.apply_pending())  # keine neuen Treffer
        fav.note_reset()  # Meldungen verpasst
        fav.warm()
        self.assertEqual(fav.app.tvh.grid, 2)

    def test_viele_aenderungen_komplett(self):
        fav, store = self.make([{'eventId': i, 'title': 'Tatort'} for i in range(1, 3001)])
        fav.warm()
        fav.note_changes(set(range(1, 2500)), set())
        fav.apply_pending()
        self.assertEqual(fav.app.tvh.grid, 2)


class CpuJetzt(unittest.TestCase):
    """Status: aktuelle CPU-Auslastung – gesamt, TVHeadend, diese App samt Kindprozessen."""
    @unittest.skipUnless(os.path.exists('/proc/stat'), 'nur Linux')
    def test_messung(self):
        from tvh_aufnahmen import status
        status.CPU_LAST.clear()
        end = time.time() + 0.3
        while time.time() < end:  # selbst etwas rechnen – das muss bei „app“ auftauchen
            pass
        c = status.cpu_now()
        self.assertEqual(set(c), {'busy', 'tvh', 'app', 'names'})
        self.assertTrue(0 <= c['app'] <= c['busy'] <= 100)
        self.assertEqual(status.proc_ticks()[os.getpid()][1], os.getppid())

    def test_last_je_arbeit(self):
        from tvh_aufnahmen import server
        st = {'system': {'cpu': {'names': {'comskip': 24.8, 'ffmpeg': 3.1}}},
              'jobs': [{'kind': 'ads'}, {'kind': 'prep'}, {'kind': 'other'}]}
        self.assertEqual([j.get('cpu') for j in server.with_job_cpu(st)['jobs']], [24.8, 3.1, None])
        self.assertEqual(server.with_job_cpu({'system': {'cpu': None}, 'jobs': [{'kind': 'ads'}]})['jobs'], [{'kind': 'ads'}])


class ProgrammKennzeichen(unittest.TestCase):
    """Das Programm kommt ohne Kennzeichen; geplant, Staffel/Folge und Favoriten liefert epg_marks einzeln nach."""
    def test_kennzeichen_ueber_sender_und_beginn(self):
        start = epg.day_start(time.time())
        evs = [{'eventId': 1, 'channelUuid': 'ard', 'start': start + 3600, 'title': 'Tatort'},
               {'eventId': 1, 'channelUuid': 'zdf', 'start': start + 7200, 'title': 'Simpsons', 'archived': True}]
        carry = [{'eventId': 9, 'channelUuid': 'ard', 'start': start - 600, 'title': 'Nacht'}]
        epg.remember_day(start, evs, carry)

        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                return {'entries': [{'channel': 'ard', 'start': start - 600},
                                    {'channel': 'zdf', 'start': start + 7200, 'broadcast': 5}]}

        class FakeSeasons:
            @staticmethod
            def attach(events):
                for e in events:
                    if e['title'] == 'Simpsons':
                        e['se'] = [3, 7]

        class FakeFavorites:
            used = 0

            @staticmethod
            def marks(events):
                events[0].update(fav=['Tatort'], favc='#f00')

        class FakeApp:
            tvh, seasons, favorites = FakeTvh(), FakeSeasons(), FakeFavorites()
        app = FakeApp()
        self.assertEqual(epg.epg_marks(app, start, 'planned')['marks'],
                         [['zdf', start + 7200, True], ['ard', start - 600, True]])
        self.assertEqual(epg.epg_marks(app, start, 'season')['marks'], [['zdf', start + 7200, [3, 7]]])
        self.assertEqual(epg.epg_marks(app, start, 'fav')['marks'], [['ard', start + 3600, [['Tatort'], '#f00']]])
        self.assertGreater(app.favorites.used, 0)
        self.assertNotIn('fav', evs[0])  # die gemerkten Sendungen bleiben ohne Kennzeichen
        with self.assertRaises(ValueError):
            epg.epg_marks(app, start, 'x')


class VeralteteTransponder(unittest.TestCase):
    """Kopien ohne Empfang: deaktivieren statt löschen (die Netzwerkerkennung legt sie sonst neu an)."""
    def test_deaktivieren(self):
        class FakeTvh:
            def __init__(self):
                self.saved = []
                self.muxes = [
                    {'uuid': 'gut', 'name': '12343.5H', 'onid': 1, 'tsid': 1097, 'scan_result': 1, 'num_svc': 11,
                     'num_chn': 1, 'enabled': 1},
                    {'uuid': 'kopie', 'name': '12343.5H', 'onid': 1, 'tsid': 1097, 'scan_result': 2, 'num_svc': 0,
                     'num_chn': 0, 'enabled': 1}]

            def call(self, path, **kw):
                if path == 'idnode/save':
                    node = json.loads(kw['node'])
                    self.saved.append(node)
                    next(m for m in self.muxes if m['uuid'] == node['uuid'])['enabled'] = node['enabled']
                    return {}
                return {'entries': self.muxes}
        tvh = FakeTvh()
        self.assertEqual([m['uuid'] for g in scan.stale_muxes(tvh)['groups'] for m in g['stale']], ['kopie'])
        self.assertEqual(scan.disable_muxes(tvh, ['kopie', 'gut'])['disabled'], ['12343.5H'])
        self.assertEqual(tvh.saved, [{'uuid': 'kopie', 'enabled': 0}])  # der gute bleibt unberührt
        self.assertEqual(scan.stale_muxes(tvh)['groups'], [])  # deaktiviert = nicht mehr veraltet

    def test_kopie_wieder_aktuell(self):
        """Sender stellt auf die Werte der deaktivierten Kopie um: erkennen, Sender umhängen, alten abschalten."""
        class FakeTvh:
            def __init__(self):
                self.muxes = [
                    {'uuid': 'alt', 'name': '12343.5H', 'onid': 1, 'tsid': 1097, 'scan_result': 2, 'num_svc': 2,
                     'num_chn': 1, 'enabled': 1},
                    {'uuid': 'neu', 'name': '12343.5H', 'onid': 1, 'tsid': 1097, 'scan_result': 1, 'num_svc': 2,
                     'num_chn': 0, 'enabled': 0}]
                self.svcs = [{'uuid': 's1', 'multiplex_uuid': 'alt', 'sid': 10, 'enabled': 1},
                             {'uuid': 's2', 'multiplex_uuid': 'neu', 'sid': 10, 'enabled': 0}]
                self.chans = [{'uuid': 'c1', 'name': 'HGTV HD', 'services': ['s1']},
                              {'uuid': 'c2', 'name': 'Anderer', 'services': ['x']}]
                self.saved = []

            def call(self, path, **kw):
                if path == 'idnode/save':
                    self.saved.append(json.loads(kw['node']))
                    return {}
                return {'entries': {'mpegts/mux/grid': self.muxes, 'mpegts/service/grid': self.svcs,
                                    'channel/grid': self.chans}[path]}
        tvh = FakeTvh()
        g = scan.revivable_muxes(tvh)['groups']
        self.assertEqual(([m['uuid'] for m in g[0]['broken']], [m['uuid'] for m in g[0]['spare']]), (['alt'], ['neu']))
        tvh.muxes[1]['enabled'] = 1  # nach revive_try
        r = scan.revive_move(tvh, 'neu')
        self.assertEqual((r['moved'], r['missing']), (['HGTV HD'], []))
        self.assertIn({'uuid': 'c1', 'services': ['s2']}, tvh.saved)
        self.assertIn({'uuid': 's2', 'enabled': 1}, tvh.saved)
        self.assertIn({'uuid': 'alt', 'enabled': 0}, tvh.saved)


class Favoriten(unittest.TestCase):
    """Abgleich der Stichwörter: ganzes Wort oder regulärer Ausdruck."""
    @staticmethod
    def ev(title, desc=''):
        return {'eventId': 1, 'title': title, 'description': desc, 'channelUuid': 'c', 'start': 1796400000,
                'stop': 1796403600}

    def hits(self, term, titles, **opts):
        m = favorites.Favorites(None).matcher(dict({'term': term}, **opts), [])
        return [t for t in titles if m(self.ev(t))]

    def test_ganzes_wort(self):
        self.assertEqual(self.hits('Star', ['Star Trek', 'Starship', 'Ein Star']), ['Star Trek', 'Ein Star'])

    def test_regex_titelanfang(self):
        titles = ['Cycling: Tour de France', 'UCI Cycling', 'cycling live']
        self.assertEqual(self.hits('^Cycling', titles, regex=True), ['Cycling: Tour de France', 'cycling live'])
        # im Volltext beginnt der Suchtext auch mit dem Titel
        self.assertEqual(self.hits('^Cycling', titles, regex=True, fulltext=True),
                         ['Cycling: Tour de France', 'cycling live'])
        # ohne regex ist ^ ein gewöhnliches Zeichen
        self.assertEqual(self.hits('^Cycling', titles), [])

    def test_regex_ungueltig(self):
        self.assertEqual(self.hits('(', ['(', 'x'], regex=True), [])

    def test_speichern_prueft_regex(self):
        class FakeApp:
            cfg = {'favorites': {'cats': [{'id': 'k', 'name': 'K'}], 'items': []}}

            def change(self, **kw):
                self.cfg = dict(self.cfg, **kw)
        fav = favorites.Favorites(FakeApp())
        fav.overview = lambda: {}
        req = {'cat': 'k', 'term': '(Tatort', 'regex': True, 'weekdays': [], 'channels': []}
        with self.assertRaises(ValueError):
            fav.save_item(req)
        fav.save_item(dict(req, term='^(Tatort|Polizeiruf)'))
        self.assertTrue(fav.app.cfg['favorites']['items'][0]['regex'])


    def test_sammelbearbeitung(self):
        class FakeApp:
            cfg = {'favorites': {'cats': [{'id': 'k', 'name': 'K'}, {'id': 'm', 'name': 'M'}], 'items': [
                {'id': 'a', 'cat': 'k', 'term': 'Tatort', 'channels': ['c1'], 'tag': '', 'weekdays': [1]},
                {'id': 'b', 'cat': 'k', 'term': 'Asterix', 'channels': [], 'tag': 't1', 'weekdays': [2]},
                {'id': 'c', 'cat': 'm', 'term': 'Tom Hanks', 'channels': ['c2'], 'tag': '', 'weekdays': [3]}]}}

            def change(self, **kw):
                self.cfg = dict(self.cfg, **kw)
        fav = favorites.Favorites(FakeApp())
        fav.overview = lambda: {}
        # Senderliste für a und b: Auswahl wird geleert, Wochentage und Stichwort bleiben
        self.assertEqual(fav.bulk_update(['a', 'b'], {'tag': 't9', 'term': 'X'})['changed'], 2)
        items = {i['id']: i for i in fav.app.cfg['favorites']['items']}
        self.assertEqual((items['a']['tag'], items['a']['channels'], items['a']['weekdays'], items['a']['term']),
                         ('t9', [], [1], 'Tatort'))
        self.assertEqual(items['b']['tag'], 't9')
        self.assertEqual((items['c']['tag'], items['c']['channels']), ('', ['c2']))  # nicht ausgewählt
        # Senderauswahl leert die Liste
        fav.bulk_update(['b'], {'channels': ['c5']})
        b = {i['id']: i for i in fav.app.cfg['favorites']['items']}['b']
        self.assertEqual((b['channels'], b['tag']), (['c5'], ''))
        with self.assertRaises(ValueError):
            fav.bulk_update(['a'], {'cat': 'gibtsnicht'})


class Staffeln(unittest.TestCase):
    """Staffel/Folge einer Sendung: ausdrücklich im EPG oder über den Episodentitel (Trakt-Tabelle)."""
    def make(self):
        se = seasons.Seasons.__new__(seasons.Seasons)  # ohne Hintergrund-Thread und Datei
        se.lock, se.queue, se.urgent, se.version, se.ov_words = threading.Lock(), {}, [], 0, {}
        se.wake = threading.Event()
        se.client_id = lambda: 'x'
        se.cache = {'family guy': {'slug': 'family-guy', 'seasons': 24, 'ts': time.time(),
                                   'eps': {'schwein und huhn': [23, 5], 'lois c k': [23, 4], 'alt': [3, 1]}}}
        return se

    def test_ausdruecklich(self):
        self.assertEqual(seasons.explicit({'title': 'Hauptstadtrevier (S02/E07)'}), (2, 7))
        self.assertEqual(seasons.explicit({'title': 'X', 'subtitle': 'Staffel 3, Folge 12'}), (3, 12))
        self.assertIsNone(seasons.explicit({'title': 'Die Simpsons', 'subtitle': 'Das schwarze Schaf'}))

    def test_serientitel(self):
        self.assertEqual(seasons.series_title('Hauptstadtrevier (S02/E07)'), 'hauptstadtrevier')
        self.assertEqual(seasons.series_title('In aller Freundschaft (1151) (Wh.)'), 'in aller freundschaft')

    def test_episodentitel(self):
        se = self.make()
        self.assertEqual(se.episode({'title': 'Family Guy', 'subtitle': 'Schwein und Huhn'}), (23, 5))
        self.assertEqual(se.episode({'title': 'Family Guy', 'subtitle': 'Lois C.K.\nZeichentrick'}), (23, 4))
        self.assertIsNone(se.episode({'title': 'Family Guy', 'subtitle': 'Zeichentrick, USA 2024'}))
        # Artikel am Anfang: im EPG „Die Straße …“, bei Trakt „Straße …“ (und umgekehrt)
        se.cache['family guy']['eps']['strasse der verdammten'] = [9, 1]
        self.assertEqual(se.episode({'title': 'Family Guy', 'subtitle': 'Die Strasse der Verdammten'}), (9, 1))
        self.assertEqual(seasons.ep_keys('The Story'), ['the story', 'story'])
        # unbekannte Folge: wird zum Nachschlagen vorgemerkt (höchstens täglich), Ergebnis None
        se.cache['family guy']['ts'] = 0
        self.assertIsNone(se.episode({'title': 'Family Guy', 'subtitle': 'Ganz neu'}, want=True))
        self.assertEqual(se.queue, {'family guy': [('Ganz neu', '')]})

    def test_beschreibung(self):
        """Ohne Episodentitel (Star Trek: Lower Decks auf Comedy Central): über die Inhaltsangabe bei Trakt."""
        se = self.make()
        se.cache['star trek lower decks'] = {'slug': 'x', 'ts': time.time(), 'eps': {}, 'ovs': [
            [5, 6, 'Mariner tut sich mit einem Ensign in Schwierigkeiten zusammen, während auf der Cerritos '
                   'Friedensgespräche zwischen verfeindeten Zivilisationen stattfinden.'],
            [2, 5, 'Mariner und Boimler versuchen, den Standort einer legendären Raumstation zu finden.']]}
        ev = {'title': 'Star Trek: Lower Decks', 'subtitle': 'Star Trek: Lower Decks',
              'description': 'Mariner tut sich mit einem Ensign in Schwierigkeiten zusammen, während auf der '
                             'Cerritos Friedensgespräche stattfinden.'}
        self.assertEqual(se.episode(ev), (5, 6))
        self.assertIsNone(se.episode(dict(ev, description='Captain Freeman muss eine schwierige Entscheidung '
                                                          'über die Zukunft ihrer Crew treffen.')))

    def test_favorit_ab_staffel(self):
        class FakeApp:
            pass
        app = FakeApp()
        app.seasons = self.make()
        fav = favorites.Favorites(app)
        evs = [dict(Favoriten.ev('Family Guy'), eventId=i, subtitle=s, stop=time.time() + 3600)
               for i, s in enumerate(['Schwein und Huhn', 'Alt', 'Unbekannt'])]
        fav.epg = lambda: (evs, [])
        fav.loaded = 1
        got = fav.matches({'term': 'Family Guy', 'season_from': 20, 'fulltext': False})
        # „Unbekannt“ zählt mit (Staffel bei Trakt nicht zuzuordnen – evtl. neu), „Alt“ (Staffel 3) nicht
        self.assertEqual([e['subtitle'] for e in got], ['Schwein und Huhn', 'Unbekannt'])
        self.assertEqual(len(fav.matches({'term': 'Family Guy', 'fulltext': False})), 3)



class Einstellungssicherung(unittest.TestCase):
    """Einstellungen der Oberfläche und Favoriten sichern und zurückspielen."""
    class FakeApp:
        def __init__(self, cfg):
            self.cfg = cfg

        def change(self, **kw):
            self.cfg = dict(self.cfg, **kw)

    def test_ohne_geheimnisse(self):
        cfg = {'password': 'geheim', 'users': {'u': 'h'}, 'auth_secret': 'x', 'trakt_id': 't', 'tvh': 'http://a:9981',
               'favorites': {'cats': [], 'items': [{'id': 'f'}]}, 'notify': {'url': 'https://ntfy.sh/x'}}
        exp = settings_backup.export_settings(cfg)
        self.assertFalse({'password', 'users', 'auth_secret', 'trakt_id'} & set(exp['settings']))
        # Zurückspielen auf einem anderen Rechner: dessen Zugang und Verbindung bleiben
        app = self.FakeApp({'password': 'neu', 'tvh': 'http://b:9981', 'favorites': {}})
        r = settings_backup.restore_settings(app, exp)
        self.assertEqual((app.cfg['password'], app.cfg['tvh'], r['favorites']), ('neu', 'http://b:9981', 1))
        self.assertEqual(app.cfg['notify']['url'], 'https://ntfy.sh/x')
        with self.assertRaises(ValueError):
            settings_backup.restore_settings(app, {'kind': 'etwas anderes', 'settings': {}})

    def test_favoriten_import(self):
        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                return {'entries': [{'uuid': 'tagB', 'name': 'ARD'}]}
        app = self.FakeApp({'favorites': {'cats': [{'id': 'k1', 'name': 'Serien'}], 'items': [
            {'id': 'x', 'cat': 'k1', 'term': 'Tatort', 'channels': [], 'tag': ''}]}})
        app.tvh = FakeTvh()
        fav = favorites.Favorites(app)
        fav.overview = lambda: {}
        fav.epg = lambda: ([], [{'uuid': 'chB', 'name': 'ZDF HD'}])
        data = {'kind': favorites.FAV_KIND, 'cats': [{'id': 'a', 'name': 'serien'}, {'id': 'b', 'name': 'Filme'}],
                'items': [{'cat': 'a', 'term': 'tatort'},  # gibt es schon
                          {'cat': 'a', 'term': 'Polizeiruf', 'channels': ['chA'], 'channel_names': ['ZDF HD']},
                          {'cat': 'b', 'term': 'Asterix', 'tag': 'tagA', 'tag_name': 'ARD'},
                          {'cat': 'b', 'term': '(', 'regex': True}]}  # ungültig
        r = fav.import_data(data, 'merge')
        self.assertEqual((r['added'], r['skipped'], r['lost']), (2, 2, 0))
        d = app.cfg['favorites']
        self.assertEqual([c['name'] for c in d['cats']], ['Serien', 'Filme'])
        items = {i['term']: i for i in d['items']}
        self.assertEqual(items['Polizeiruf']['channels'], ['chB'])  # über den Sendernamen zugeordnet
        self.assertEqual(items['Asterix']['tag'], 'tagB')
        self.assertEqual(items['Polizeiruf']['cat'], 'k1')
        r = fav.import_data(data, 'replace')
        self.assertEqual(len(app.cfg['favorites']['items']), 3)



class Schnittmarken(unittest.TestCase):
    """Beginn, Werbung, Ende: was übrig bleibt, was beim Abspielen übersprungen wird, Dateinamen."""
    def test_teile(self):
        m = marks.clean({'start': 60, 'end': 3000, 'ads': [[1500, 1800], [600, 900]]}, 3600)
        self.assertEqual(m['ads'], [[600.0, 900.0], [1500.0, 1800.0]])  # sortiert
        self.assertEqual(marks.keep_parts(m, 3600), [[60.0, 600.0], [900.0, 1500.0], [1800.0, 3000.0]])
        self.assertEqual(marks.skip_blocks(m, 3600), [[0, 60.0], [600.0, 900.0], [1500.0, 1800.0], [3000.0, 3600]])
        # nur Werbung, kein Beginn/Ende
        self.assertEqual(marks.keep_parts({'ads': [[0, 30]]}, 100), [[30, 100]])

    def test_vor_nachlauf(self):
        # Enid Blyton: 15 min Vor-/Nachlauf, 30 s Aufwärmzeit, Datei 3591 s
        e = {'start': 10000, 'stop': 11789, 'start_real': 9070, 'stop_real': 12689}
        self.assertEqual(marks.padding_marks(e, 3591), {'start': 902, 'end': 2691})
        # ohne Vorlauf (schon geschnitten): kein Vorschlag
        self.assertEqual(marks.padding_marks({'start': 100, 'stop': 2886, 'start_real': 70, 'stop_real': 2886}, 2786),
                         {'start': None, 'end': None})

    def test_pruefung(self):
        for bad in ({'start': 100, 'end': 50}, {'ads': [[10, 5]]}, {'ads': [[10, 50], [40, 60]]}, {'start': 9999}):
            with self.assertRaises(ValueError):
                marks.clean(bad, 3600)

    def test_schnitt_auf_rechtes_ibild(self):
        """Geschnitten wird genau am I-Bild der Marke: Teile beginnen mit ihm (Beginn, Werbung endet) und enden mit
        dem Bild davor (Ende, Werbung beginnt); genau ausgesiebt wird in part_cmd. Liegt die Marke auf einem I-Bild, ist es genau dieses."""
        self.assertEqual(marks.first_key([10.0, 10.64, 11.28], 10.64), 10.64)
        self.assertEqual(marks.first_key([10.0, 10.64, 11.28], 10.7), 11.28)
        orig = marks.keyframes_around
        marks.keyframes_around = lambda fn, t: {'prev': t - 0.3, 'next': t + 0.2, 'cut': t + 0.2}
        try:
            self.assertEqual(marks.snap_parts('x', [[0, 50], [80, 100], [110, 120]], 120),
                             [[0, 50.2], [80.2, 100.2], [110.2, 120]])
        finally:
            marks.keyframes_around = orig

    def test_wiedergabe_wie_schnitt(self):
        """Der Player springt dorthin, wo geschnitten wird: Beginn/Werbung-Ende aufs rechte I-Bild (knapp dahinter),
        Ende/Werbung-Beginn knapp davor; Dateianfang und -ende bleiben."""
        orig = marks.keyframes_around
        marks.keyframes_around = lambda fn, t: {'prev': t - 0.3, 'next': round(t + 0.64, 2), 'cut': round(t + 0.64, 2)}
        try:
            got = marks.snap_marks('x', {'start': 363.96, 'end': 1242.28, 'ads': [[600, 900], [1000, 3599.8]]}, 3600)
            self.assertEqual(got, {'start': 364.62, 'end': 1242.91, 'ads': [[600.63, 900.66], [1000.63, 3599.8]]})
            self.assertEqual(marks.snap_marks('x', {'start': 0.2, 'end': None, 'ads': []}, 3600),
                             {'start': 0.2, 'end': None, 'ads': []})
        finally:
            marks.keyframes_around = orig

    def test_ffmpeg_teil(self):
        base = mock.patch.object(marks, 'file_base', lambda fn: 5000.5)
        base.start()
        self.addCleanup(base.stop)
        lead = mock.patch.object(marks, 'key_lead', lambda fn, t: 0.5)
        lead.start()
        self.addCleanup(lead.stop)
        val = lambda c, o: c[c.index(o) + 1]
        with mock.patch.object(marks, 'can_drop', lambda: True):
            cmd = marks.part_cmd('/a/b.ts', 780, 2500, 505)  # 1 s früher angesetzt, davor ausgesiebt
            self.assertEqual(val(cmd, '-bsf:v'), 'noise=drop=lt(pts*tb\\,0.990)+gte(dts*tb\\,1720.495)')
            self.assertEqual(val(cmd, '-bsf:a'), 'noise=drop=lt(pts*tb\\,0.990)')
            self.assertEqual((val(cmd, '-ss'), val(cmd, '-t'), val(cmd, '-output_ts_offset')),
                             ('780.000', '1721.000', '504.000'))  # die Zeiten beginnen 1 s vor dem Dateianfang
            start = marks.part_cmd('/a/b.ts', 0, 2500, 0)  # Dateianfang: vorne nichts weglassen
            self.assertEqual(val(start, '-bsf:v'), 'noise=drop=gte(dts*tb\\,2499.495)')
            self.assertNotIn('-bsf:a', start)
        with mock.patch.object(marks, 'can_drop', lambda: False):  # altes ffmpeg
            cmd = marks.part_cmd('/a/b.ts', 780, 2500, 505)
            self.assertNotIn('-bsf:v', cmd)
            self.assertEqual((val(cmd, '-ss'), val(cmd, '-t')), ('781.020', '1719.750'))
        # gelesen wird höchstens bis kurz hinter dem Ende (sonst wartet ffmpeg auf seltene Untertitel)
        src = marks.part_cmd("/a/Terminator's.ts", 780, 2500, 0)
        text = base64.b64decode(src[src.index('-i') + 1].split(',', 1)[1]).decode()
        self.assertIn("file 'file:/a/Terminator'\\''s.ts'", text)
        self.assertIn('inpoint 4999.500000\noutpoint 7505.500000', text)

    def test_uebergang_glaetten(self):
        # HGTV: letzte Nummer 215, es geht mit 88 weiter – 129 im Kreis vorwärts gilt als rückwärts (Standbild)
        first, after = [88, 94, 90, 92, 120], [122, 118, 130]
        got = joins.shifts([209, 215, 211], [first, after], 256)
        self.assertTrue(got)
        for r, in got:
            self.assertTrue(0 < (88 - r - 211) % 256 < 128)
            self.assertTrue(0 < (122 - (90 - r)) % 256 < 128)
        self.assertEqual(joins.shifts([209, 215, 211], [[20, 26], [50]], 256), [])  # geht vorwärts: nichts tun
        # nur wenig zurück: ein Abschnitt reicht nicht, über mehrere verteilen
        got = joins.shifts([100, 110, 104], [[90, 98, 140], [142, 190], [192, 240], [242]], 256)
        self.assertTrue(got and len(got[0]) > 1 and got[0] == sorted(got[0], reverse=True))

        def ue(v):
            v = bin(v + 1)[2:]
            return '0' * (len(v) - 1) + v

        def nal(kind, bits):
            bits += '1' + '0' * (-(len(bits) + 1) % 8)
            return b'\x00\x00\x01' + bytes([kind]) + bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
        sps = nal(0x67, '01001101' + '0' * 16 + ue(0) + ue(4) + ue(0) + ue(4) + ue(4) + '0' + ue(44) + ue(17) + '0')
        head = ue(0) + ue(7) + ue(0) + '10110101' + '0'
        raw = bytearray(sps + nal(0x65 & 0x61, head + '01011000' + '10' * 90))
        p = joins.Picture(raw, [], {})
        self.assertEqual((p.key, p.idr, p.poc), (True, False, 88))
        q = joins.Picture(p.shifted(40, 8), [], {})
        self.assertEqual((q.poc, len(q.raw), sum(x != y for x, y in zip(q.raw, raw)) <= 2), (48, len(raw), True))

    def test_dateinamen(self):
        rec = {'title': 'Die Simpsons', 'subtitle': 'Hochzeit auf klingonisch', 'channel': 'ProSieben',
               'start': 1795072995, 'filename': '/x/Die Simpsons.ts'}
        names = marks.file_names(rec, (15, 17))
        self.assertEqual(names[0], 'S15E17 - Die Simpsons - Hochzeit auf klingonisch.ts')
        self.assertIn('Die Simpsons - S15E17 - Hochzeit auf klingonisch.ts', names)
        film = marks.file_names({'title': 'Stirb langsam: Teil 1', 'subtitle': 'Action, USA 1988',
                                 'filename': '/x/a.ts'})
        self.assertEqual(film[0], 'Stirb langsam Teil 1 (1988).ts')  # Doppelpunkt geht in Dateinamen nicht

    def test_schneiden_nur_in_ruhe(self):
        """Geschnitten wird nur, wenn nichts läuft – Aufnahme, Fernsehen über TVHeadend, Wiedergabe."""
        class FakeTvh:
            subs, recs = [], []

            def call(self, path, **kw):
                return {'entries': self.subs if path == 'status/subscriptions' else self.recs}

        class FakeApp:
            tvh, ads = FakeTvh(), None
        c = cutter.Cutter.__new__(cutter.Cutter)
        c.app = FakeApp()
        c.prep = {}
        self.assertIsNone(c.idle_reason())
        c.app.tvh.subs = [{'title': 'epggrab'}, {'title': 'scan'}]  # zählt nicht
        self.assertIsNone(c.idle_reason())
        c.app.tvh.subs = [{'title': 'Kodi'}]
        self.assertEqual(c.idle_reason(), 'stream')
        c.app.tvh.subs, c.app.tvh.recs = [], [{'sched_status': 'recording'}]
        self.assertEqual(c.idle_reason(), 'rec')


class NachDemSchneiden(unittest.TestCase):
    """Nach dem Schneiden gehören Marken, erkannte Werbung und Gesehen-Status zur alten Datei – zurückgesetzt."""
    def test_alles_zurueck(self):
        with tempfile.TemporaryDirectory() as d:
            old_dir = ads.DIR
            ads.DIR = d
            try:
                saved, deleted_marks = [], []

                class FakeTvh:
                    @staticmethod
                    def call(path, **kw):
                        if path == 'idnode/save':
                            saved.append(json.loads(kw['node']))
                        return {'entries': []}

                class FakeMarks:
                    @staticmethod
                    def delete(u):
                        deleted_marks.append(u)

                class FakeApp:
                    cfg = {'ads_mode': 'manual'}
                    tvh, marks = FakeTvh(), FakeMarks()
                app = FakeApp()
                app.ads = ads.Ads(app)
                with open(os.path.join(d, 'alt.json'), 'w') as f:
                    json.dump({'ads': [[60, 300]], 'duration': 3600}, f)
                app.ads.results['alt'] = {'ads': [[60, 300]], 'duration': 3600}
                app.ads.wanted = ['alt']
                c = cutter.Cutter.__new__(cutter.Cutter)
                c.app = app
                c.after('alt')
                self.assertEqual(deleted_marks, ['alt'])
                self.assertEqual(saved, [{'uuid': 'alt', 'playcount': 0, 'playposition': 0}])
                self.assertNotIn('alt', app.ads.results)
                self.assertEqual(app.ads.wanted, [])
                self.assertFalse(os.path.exists(os.path.join(d, 'alt.json')))
                app.ads.cut_done('neu', 3000)  # geschnitten: gilt als ohne Werbung, keine automatische Suche
                self.assertEqual(ads.Ads(app).results['neu']['ads'], [])
            finally:
                ads.DIR = old_dir


class Benachrichtigungen(unittest.TestCase):
    """TVHeadend meldet Änderungen an Aufnahmen (comet) – dann nachsehen statt jede Minute."""
    def test_dvrentry(self):
        ev = tvh_events.TvhEvents(None, start=False)
        calls = []
        ev.on_dvr_change(lambda: calls.append(1))
        self.assertFalse(ev.alive)
        ev.handle({'boxid': 'abc', 'messages': [{'notificationClass': 'input_status'}]})
        self.assertEqual((ev.boxid, ev.alive, ev.dvr_changed.is_set(), calls), ('abc', True, False, []))
        ev.handle({'messages': [{'notificationClass': 'dvrentry', 'change': ['u1']}]})
        self.assertEqual((ev.boxid, ev.dvr_changed.is_set(), calls), ('abc', True, [1]))

class TunerFrei(unittest.TestCase):
    """Live-TV: Meldung „kein Tuner frei“ nur, wenn es wirklich nicht geht – IPTV zählt nach der Grenze des Netzes."""
    @staticmethod
    def busy(inputs, chan, limit=0):
        svc = [{'uuid': 's1', 'multiplex': 'Eins', 'network': 'IPTV'}, {'uuid': 's2', 'multiplex': 'Zwei', 'network': 'IPTV'},
               {'uuid': 's3', 'multiplex': '10817.5V', 'network': 'DVB-S'}, {'uuid': 's4', 'multiplex': '11111H', 'network': 'DVB-S'}]
        data = {'status/inputs': inputs, 'mpegts/service/grid': svc,
                'channel/grid': [{'uuid': 'c%d' % n, 'services': ['s%d' % n]} for n in range(1, 5)]
                + [{'uuid': 'beide', 'services': ['s2', 's4']}],
                'mpegts/network/grid': [{'networkname': 'IPTV', 'max_streams': limit}, {'networkname': 'DVB-S'}]}

        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                return {'entries': data.get(path, [])}
        return player.tuners_busy(FakeTvh(), chan)

    def test_iptv(self):
        rec = [{'input': 'IPTV #1', 'stream': 'Eins in IPTV', 'subs': 1, 'weight': 300}]
        self.assertIsNone(self.busy(rec, 'c2'))  # unbegrenzt – trotz laufender Aufnahme
        self.assertIsNone(self.busy(rec, 'c2', 2))
        self.assertIn('IPTV', self.busy(rec, 'c2', 1))  # Grenze erreicht
        self.assertIsNone(self.busy(rec, 'c1', 1))  # läuft schon
        self.assertIsNone(self.busy([dict(rec[0], weight=4)], 'c2', 1))  # EPG-Sammler wird verdrängt
        dvb = {'input': 'M88 #0', 'stream': '10817.5V in DVB-S', 'subs': 1, 'weight': 300}
        self.assertIsNone(self.busy(rec + [dvb], 'c2'))  # DVB voll: für IPTV egal
        self.assertIsNone(self.busy(rec + [dvb], 'beide', 2))

    def test_dvb(self):
        dvb = {'input': 'M88 #0', 'stream': '10817.5V in DVB-S', 'subs': 1, 'weight': 300}
        iptv = {'input': 'IPTV #1', 'stream': 'Eins in IPTV', 'subs': 1, 'weight': 300}
        self.assertTrue(self.busy([dvb], 'c4'))
        self.assertIsNone(self.busy([dvb], 'c3'))  # gleicher Transponder
        self.assertIsNone(self.busy([dvb, {'input': 'M88 #1', 'subs': 0}, iptv], 'c4'))
        self.assertTrue(self.busy([dvb, iptv], 'beide', 1))


class StaffelFolge(unittest.TestCase):
    """Wird ein Eintrag neu angelegt (Schneiden, Beschreibung ändern), bleiben Staffel/Folge und Serienaufnahme."""
    class FakeTvh:
        """Verhält sich beim Anlegen wie TVHeadend 4.3: „episode_disp“ zählt nicht, Dubletten werden abgelehnt."""
        def __init__(self, dedup=True, admin=True, reject=False):
            self.dedup, self.admin, self.reject, self.created = dedup, admin, reject, []
            self.e = {'uuid': 'alt', 'title': {'ger': 'Serie'}, 'disp_title': 'Serie', 'autorec': 'ar',
                      'episode_disp': 'Staffel 2.Folge 5/10', 'channelname': 'ZDF', 'start': 1, 'stop': 2}

        def call(self, path, **kw):
            if path == 'raw/export':
                if not self.admin:
                    raise urllib.error.HTTPError('', 403, '', None, None)
                return [{'episode': {'enum': 5, 'ecnt': 10, 'snum': 2},
                         'files': [{'filename': 'x', 'size': 1, 'start': 3, 'stop': 4, 'info': [{'type': 'H264'}]}]}]
            if path == 'idnode/load':
                return {'entries': [{'params': [{'id': k, 'value': v} for k, v in self.e.items()]}]}
            if path == 'idnode/save':
                self.e.update(json.loads(kw['node']))
                return {}
            conf = json.loads(kw['conf'])
            if self.reject or conf.get('autorec') and self.dedup and self.e['disp_title'] == conf['title']['ger']:
                return {}
            self.created.append(conf)
            return {'uuid': 'neu'}

    def test_schreibweise(self):
        for s, want in (('Staffel 2.Folge 5/10', 'Season 2.Episode 5/10'), ('Season 2.Episode 5', 'Season 2.Episode 5'),
                        ('s02.e05', 'Season 2.Episode 5'), ('Folge 7', 'Episode 7'), ('e10', 'Episode 10'),
                        ('Staffel 3', 'Staffel 3'), ('S02E05 frei', 'S02E05 frei'), ('', '')):
            self.assertEqual(recordings.episode_text(s), want)

    def test_kopie(self):
        for admin, want in ((True, {'enum': 5, 'ecnt': 10, 'snum': 2}), (False, 'Season 2.Episode 5/10')):
            t = self.FakeTvh(admin=admin)
            conf = recordings.copy_conf(t, 'alt', dict(t.e))
            self.assertEqual(recordings.create_copy(t, conf, 'alt'), 'neu')
            self.assertEqual((t.created[0]['episode'], t.created[0]['autorec']), (want, 'ar'))
            self.assertNotIn('episode_disp', t.created[0])

    def test_technische_angaben(self):
        """Auch EPG-Kennung, Fehlerzähler, Schalter, Ersteller und die Spuren der Datei bleiben."""
        same = {'dvb_eid': 7, 'directory': 'Serie', 'noresched': True, 'norerecord': True, 'errors': 3, 'data_errors': 2,
                'create': 5, 'watched': 6}
        t = self.FakeTvh()
        t.e.update(same, creator='anna')
        conf = recordings.copy_conf(t, 'alt', dict(t.e))
        self.assertEqual({k: conf[k] for k in same}, same)
        t.e['creator'] = 'tool'  # wie TVHeadend beim Anlegen
        self.assertEqual(recordings.create_copy(t, conf, 'alt'), 'neu')
        self.assertEqual((t.e['uuid'], t.e['creator']), ('neu', 'anna'))
        self.assertEqual(recordings.file_details(t, 'alt'), {'info': [{'type': 'H264'}], 'start': 3, 'stop': 4})
        self.assertEqual(recordings.file_details(t, 'alt', times=False), {'info': [{'type': 'H264'}]})
        self.assertEqual(recordings.file_details(self.FakeTvh(admin=False), 'alt'), {})

    def test_abgelehnt_titel_zurueck(self):
        t = self.FakeTvh(reject=True)
        self.assertIsNone(recordings.create_copy(t, recordings.copy_conf(t, 'alt', dict(t.e)), 'alt'))
        self.assertEqual(t.e['disp_title'], 'Serie')

    def test_nachtragen(self):
        t = self.FakeTvh()
        t.e.update(episode_disp='', channel='zdf')
        c = cutter.Cutter.__new__(cutter.Cutter)
        c.lock, c.state, c.save = threading.Lock(), {'done': {'alt': {}}}, lambda: None

        class App:
            tvh = t

            class archive:
                @staticmethod
                def at(ch, start):
                    return {'title': 'Serie', 'episodeOnscreen': 's02.e05'}
        c.app = App
        c.fix_episodes()
        self.assertEqual((t.e['episode_disp'], c.state['episodes_fixed']), ('Season 2.Episode 5', True))


class SchnittEinsetzen(unittest.TestCase):
    """Die geschnittene Datei ersetzt die Aufnahme absturzsicher: entweder das ganze Original oder die ganze neue
    Datei ist da, und nach einem Neustart wird ein halb erledigter Austausch zu Ende geführt statt neu geschnitten."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.saved = (cutter.STATE, cutter.entry_info, cutter.file_moved, cutter.time.sleep)
        cutter.STATE = os.path.join(d, 'state', 'schneiden.json')
        self.files = {'alt': None}  # Datei des Eintrags in TVHeadend
        cutter.entry_info = lambda tvh, u: {'filename': self.files.get(u)}
        cutter.file_moved = lambda tvh, a, b: self.files.update(alt=b)
        cutter.time.sleep = lambda s: None
        c = self.c = cutter.Cutter.__new__(cutter.Cutter)
        c.lock, c.running, c.prep, c.swept = threading.Lock(), None, {}, True
        c.state = {'queue': [{'uuid': 'alt', 'keep': True, 'title': 'T'}], 'done': {}}
        self.reset = []
        c.after = self.reset.append
        c.set_length = lambda u, s, playcount=None, times=None: 'neu'

        class FakeApp:
            tvh = None
        c.app = FakeApp()
        self.rec = os.path.join(d, 'Film.ts')
        self.write(self.rec, b'ORIGINAL')

    def tearDown(self):
        cutter.STATE, cutter.entry_info, cutter.file_moved, cutter.time.sleep = self.saved
        self.tmp.cleanup()

    @staticmethod
    def write(p, data):
        with open(p, 'wb') as f:
            f.write(data)

    @staticmethod
    def read(p):
        with open(p, 'rb') as f:
            return f.read()

    def new_cut(self, fn):
        tmp = cutter.tmp_path(fn)
        self.write(tmp, b'GESCHNITTEN')
        return tmp, {'fn': fn, 'want': 100.0, 'size': 8}

    def test_behalten_ueberschreibt_kein_altes_original(self):
        self.files['alt'] = self.rec
        old = os.path.join(self.tmp.name, 'Film.original.ts')
        self.write(old, b'ERSTER SCHNITT')
        tmp, pl = self.new_cut(self.rec)
        res = self.c.install('alt', pl, tmp, keep=True, title='T')
        self.assertTrue(res['ok'])
        self.assertEqual(self.read(self.rec), b'GESCHNITTEN')
        self.assertEqual(self.read(old), b'ERSTER SCHNITT')
        self.assertEqual(self.read(os.path.join(self.tmp.name, 'Film.original-2.ts')), b'ORIGINAL')
        self.assertEqual((self.c.state['queue'], list(self.c.state['done']), self.reset), ([], ['neu'], ['alt']))
        self.assertNotIn('install', self.c.state)

    def test_fehler_beim_umschalten_laesst_original(self):
        mkv = os.path.join(self.tmp.name, 'Film.mkv')
        os.rename(self.rec, mkv)
        self.files['alt'] = mkv
        tmp, pl = self.new_cut(mkv)
        real = cutter.os.replace

        def broken(a, b):
            if a == tmp:
                raise OSError('Platte weg')
            return real(a, b)
        cutter.os.replace = broken
        try:
            with self.assertRaises(OSError):
                self.c.install('alt', pl, tmp, keep=False)
        finally:
            cutter.os.replace = real
        self.assertEqual(self.read(mkv), b'ORIGINAL')
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'Film.ts')))
        self.assertNotIn('install', self.c.state)
        self.assertEqual(len(self.c.state['queue']), 1)

    def absturz(self, nach_umschalten):
        """install bis kurz vor bzw. nach dem Umschalten laufen lassen, dann „abstürzen“."""
        self.files['alt'] = self.rec
        tmp, pl = self.new_cut(self.rec)
        real_replace, real_finish, real_remove = cutter.os.replace, self.c.finish, cutter.os.remove

        class Absturz(BaseException):
            pass

        def crash_before(a, b):
            if a == tmp:  # ein echter Absturz räumt nichts mehr auf
                self.c.save = lambda: None
                cutter.os.remove = lambda p: None
                raise Absturz
            return real_replace(a, b)

        def crash_after(rec):
            raise Absturz
        if nach_umschalten:
            self.c.finish = crash_after
        else:
            cutter.os.replace = crash_before
        try:
            with self.assertRaises(Absturz):
                self.c.install('alt', pl, tmp, keep=True, title='T')
        finally:
            cutter.os.replace, cutter.os.remove = real_replace, real_remove
            self.c.finish = real_finish
            self.c.__dict__.pop('save', None)
        # Neustart: der Vermerk steht in der Datei
        with open(cutter.STATE) as f:
            self.c.state = json.load(f)
        self.c.state['queue'] = [{'uuid': 'alt', 'keep': True, 'title': 'T'}]
        self.c.resume()
        return tmp

    def test_absturz_nach_umschalten_wird_abgeschlossen(self):
        self.absturz(True)
        self.assertEqual(self.read(self.rec), b'GESCHNITTEN')
        self.assertEqual(self.read(os.path.join(self.tmp.name, 'Film.original.ts')), b'ORIGINAL')
        self.assertEqual(self.c.state['queue'], [])  # nicht noch einmal schneiden
        self.assertIn('neu', self.c.state['done'])
        self.assertEqual(self.reset, ['alt'])
        self.assertNotIn('install', self.c.state)

    def test_absturz_vor_umschalten_bleibt_original(self):
        tmp = self.absturz(False)  # der zweite Name des Originals lag noch da – resume() räumt ihn weg
        self.assertEqual(self.read(self.rec), b'ORIGINAL')
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'Film.original.ts')))
        self.assertFalse(os.path.exists(tmp))
        self.assertEqual(len(self.c.state['queue']), 1)  # wird normal neu geschnitten
        self.assertEqual(self.reset, [])
        self.assertNotIn('install', self.c.state)


class ProgrammTag(unittest.TestCase):
    """Eine leere oder abgebrochene Antwort von TVHeadend ist ein Fehler, kein leeres Programm; ist der Tag nicht im
    Cache, lädt ihn nur eine der gleichzeitigen Kennzeichen-Abfragen."""
    def test_leere_antwort_ist_fehler(self):
        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                return {}

        with self.assertRaises(OSError):
            epg.epg_day(FakeTvh(), None, None, 1796770800)

    def test_kalter_cache_nur_einmal_geladen(self):
        loads, real = [], epg.epg_day
        day = epg.day_start(time.time())

        def slow_day(tvh, posters, archive, start=None):
            loads.append(start)
            time.sleep(0.2)
            epg.remember_day(start, [], [])

        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                return {'entries': []}

        class FakeApp:
            tvh, posters, archive, favorites = FakeTvh(), None, None, None
        epg.DAYS.pop(day, None)
        epg.epg_day = slow_day
        try:
            ts = [threading.Thread(target=epg.epg_marks, args=(FakeApp(), day, 'planned')) for _i in range(3)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        finally:
            epg.epg_day = real
            epg.DAYS.pop(day, None)
        self.assertEqual(loads, [day])


class SenderLogo(unittest.TestCase):
    """Fehlende Logo-Datei: kein kaputtes Bild; ein hochgeladenes Logo landet unter dem Namen aus „icon“."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'dynsportmix.png')
        self.ch = {'uuid': 'u1', 'icon': 'file://' + self.path, 'icon_public_url': 'imagecache/558'}

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, data, ch=None):
        import io
        c = ch or self.ch

        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                return {'entries': [c]}
        return channels.set_icon(FakeTvh(), c['uuid'], len(data), io.BytesIO(data))

    def test_icon_url(self):
        self.assertEqual(tvh.icon_url(self.ch), '')  # Datei fehlt
        with open(self.path, 'wb') as f:
            f.write(b'x')
        self.assertEqual(tvh.icon_url(self.ch), '/api/icon?id=558')
        fremd = dict(self.ch, icon='file:///gibt/es/nicht/x.png')  # TVHeadend auf einem anderen Rechner
        self.assertEqual(tvh.icon_url(fremd), '/api/icon?id=558')

    def test_png_hochladen(self):
        png = b'\x89PNG\r\n\x1a\n' + b'0' * 50
        r = self.upload(png)
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), png)
        self.assertTrue(r['icon'].startswith('/api/icon?id=558&v='))
        self.assertEqual(os.listdir(self.tmp.name), ['dynsportmix.png'])  # keine Reste

    def test_kein_bild_und_kein_pfad(self):
        with self.assertRaises(ValueError):
            self.upload(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
        with self.assertRaises(ValueError):
            self.upload(b'\x89PNG\r\n\x1a\n', dict(self.ch, icon='https://example.org/logo.png'))
        self.assertFalse(os.path.exists(self.path))


class KonfliktIptv(unittest.TestCase):
    """Konflikte: DVB-Muxe gegen die Zahl der Tuner, IPTV je Netz gegen „Maximum # input streams“ (0 = unbegrenzt)."""
    def ctx(self, limit):
        return {'tuners': 1, 'chan_mux': {'i1': 'm1', 'i2': 'm2', 'i3': 'm3', 'd1': 'x1', 'd2': 'x2'},
                'mux_net': {'m1': 'ip', 'm2': 'ip', 'm3': 'ip', 'x1': 'sat', 'x2': 'sat'},
                'limits': {'ip': limit}, 'names': {'ip': 'Mein IPTV'}}

    @staticmethod
    def rec(u, ch):
        return {'uuid': u, 'channel': ch, 'start_real': 1000, 'stop_real': 2000, 'disp_title': u}

    def test_iptv(self):
        es = [self.rec('a', 'i1'), self.rec('b', 'i2'), self.rec('c', 'i3')]
        self.assertEqual(schedule.conflicts(None, es, self.ctx(0))['groups'], [])  # unbegrenzt
        g = schedule.conflicts(None, es, self.ctx(2))['groups']
        self.assertEqual([(x['uuids'], x['limit'], x['network']) for x in g], [(['a', 'b', 'c'], 2, 'Mein IPTV')])

    def test_dvb_wie_bisher(self):
        es = [self.rec('a', 'd1'), self.rec('b', 'd2'), self.rec('c', 'i1')]
        g = schedule.conflicts(None, es, self.ctx(0))['groups']
        self.assertEqual([(x['uuids'], x['limit'], 'network' in x) for x in g], [(['a', 'b'], 1, False)])


class FavoritenSenderliste(unittest.TestCase):
    """Ändert sich eine Senderliste, werden Favoriten mit dieser Liste neu ermittelt."""
    def test_liste_geaendert(self):
        now = time.time()
        chans = [{'uuid': 'A', 'tags': ['T']}, {'uuid': 'B', 'tags': []}]
        evs = [{'eventId': 1, 'channelUuid': 'A', 'title': 'Tatort', 'start': now + 60, 'stop': now + 3600},
               {'eventId': 2, 'channelUuid': 'B', 'title': 'Tatort', 'start': now + 60, 'stop': now + 3600}]

        class FakeTvh:
            @staticmethod
            def call(path, **kw):
                if path == 'epg/events/grid':
                    return {'entries': evs}
                if path == 'channel/grid':
                    return {'entries': [dict(c, tags=list(c['tags'])) for c in chans]}
                return {'entries': []}

        class FakeApp:
            cfg = {'favorites': {'cats': [], 'items': [
                {'id': 'f1', 'term': 'Tatort', 'fulltext': False, 'tag': 'T'},
                {'id': 'f2', 'term': 'Tatort', 'fulltext': False}]}}
            tvh = FakeTvh()
        fav = favorites.Favorites(FakeApp())
        items = FakeApp.cfg['favorites']['items']
        self.assertEqual([e['eventId'] for e in fav.matches(items[0])], [1])
        self.assertEqual(len(fav.matches(items[1])), 2)
        chans[1]['tags'].append('T')  # B kommt in die Liste
        fav.note_channels()
        self.assertTrue(fav.apply_pending())
        self.assertEqual(list(fav.hit_sets), [fav.item_key(items[1])])  # ohne Liste: bleibt
        self.assertEqual([e['eventId'] for e in fav.matches(items[0])], [1, 2])


class FolgeImTitel(unittest.TestCase):
    """„Die Märchenbraut (9/13)“: Folgennummer im Titel – Bild- und Episodensuche nehmen den Serientitel."""
    def test_serientitel(self):
        self.assertEqual(seasons.series_title('Die Märchenbraut (9/13)'), 'die märchenbraut')
        self.assertEqual(seasons.series_title('Hauptstadtrevier (S02/E07) (Wh.)'), 'hauptstadtrevier')
        self.assertEqual(posters.poster_key({'title': 'Die Märchenbraut (10/13)'}),
                         posters.poster_key({'title': 'Die Märchenbraut (9/13)'}))
        self.assertEqual(posters.poster_key({'title': 'Die Märchenbraut (9/13)'}), 'Die Märchenbraut')

    def test_senderansicht_sucht_nicht_von_selbst(self):
        p = posters.Posters.__new__(posters.Posters)  # ohne Hintergrund-Thread
        p.lock, p.queue, p.wake, p.client_id, p.trakt_bad = threading.Lock(), [], threading.Event(), (lambda: None), None
        p.cache = {'Bekannt': {'poster': {'thumb': 'x.jpg', 'src': 'tvmaze'}, 'ts': time.time()}}
        evs = [{'title': 'Bekannt', 'start': 0, 'stop': 600}, {'title': 'Neu (3/13)', 'start': 0, 'stop': 600}]
        self.assertEqual(posters.attach(p, evs, min_duration=0, lookup=False), 1)
        self.assertEqual((evs[0]['poster']['thumb'], evs[1]['poster_pending'], p.queue), ('x.jpg', True, []))
        self.assertEqual(p.get('Neu', urgent=True), 'pending')  # erst die Nachfrage (Zeile sichtbar) sucht
        self.assertEqual(p.queue, ['Neu'])

    def test_originaltitel_aus_wikidata(self):
        entity = {'claims': {'P1476': [{'mainsnak': {'datavalue': {'value': {
                      'text': 'Arthur et les enfants de la Table ronde', 'language': 'fr'}}}}]},
                  'labels': {'de': {'value': 'Arthur und die Freunde der Tafelrunde'},
                             'fr': {'value': 'Arthur et les enfants de la Table Ronde'},
                             'en': {'value': 'Arthur and the Children of the Round Table'}}}
        self.assertEqual(posters.titles_from_entity(entity, 'Arthur und die Freunde der Tafelrunde'),
                         ['Arthur et les enfants de la Table ronde', 'Arthur and the Children of the Round Table'])

    def test_episode_nur_aus_bekanntem(self):
        s = seasons.Seasons.__new__(seasons.Seasons)  # ohne Hintergrund-Thread
        s.client_id, s.lock, s.queue, s.ov_words, s.urgent = (lambda: 'id'), threading.Lock(), {}, {}, []
        s.wake = threading.Event()
        s.cache = {'die märchenbraut': {'eps': {'der zauberring': [1, 9]}, 'ts': time.time(), 'v': seasons.VERSION}}
        e = {'title': 'Die Märchenbraut (9/13)', 'subtitle': 'Der Zauberring'}
        self.assertEqual(s.episode(e, want=True), (1, 9))  # Trakt kennt sie schon: zeigen
        neu = {'title': 'Pumuckl (3/26)', 'subtitle': 'Der Geburtstag'}
        self.assertIsNone(s.episode(neu, want=True, urgent=True))
        self.assertEqual((s.queue, s.urgent), ({}, []))  # aber nicht eigens suchen


class AufnahmeImPlayer(unittest.TestCase):
    """live_event: Welche Sendung nimmt der Knopf im Live-Player auf?"""
    def ask(self, at, recs=(), pending=False):
        now = time.time()
        ev = lambda i, a, b, ch='c': {'eventId': i, 'title': f'S{i}', 'channelUuid': ch, 'start': now + a, 'stop': now + b}

        class FakeTvh:
            def call(self, path, **kw):
                if path == 'epg/events/grid':
                    return {'entries': [ev(3, 600, 900), ev(2, -600, 600)]}
                return {'entries': [dict(ev(0, *r), channel='c', sched_status='recording') for r in recs]}

        class Archive:
            def day(self, a, b):
                return [e for e in (ev(1, -1800, -600), ev(9, -1800, -500, 'x'), ev(2, -600, 600)) if a <= e['start'] < b]

        class Shift:
            def coverage(self, *a):
                return {'pending': True} if pending else {}
        from tvh_aufnahmen import live
        return live.live_event(FakeTvh(), Archive(), Shift(), 'c', at and now + at)

    def test_sendung(self):
        r = self.ask(None)
        self.assertEqual((r['eventId'], r['ended'], r['rec']), (2, False, False))
        r = self.ask(-700)  # zurückgespult in die vorige
        self.assertEqual((r['eventId'], r['ended'], r['rec']), (1, True, False))
        self.assertTrue(self.ask(-700, pending=True)['rec'])
        self.assertEqual(self.ask(-5000), {})

    def test_laeuft(self):
        self.assertTrue(self.ask(None, [(-600, 600)])['rec'])
        self.assertFalse(self.ask(None, [(-1800, -600)])['rec'])  # Nachlauf der vorigen


class Bilderreihe(unittest.TestCase):
    def test_stellen(self):
        k = [round(i * 0.64, 2) for i in range(1000)]  # 0 … 639,36
        r = marks.strip_times(k, 100, 5, 4)
        self.assertEqual(r[4], 99.84)
        self.assertTrue(all(x in k for x in r))
        self.assertTrue(all(abs(b - a - 5) < 0.7 for a, b in zip(r, r[1:])))
        self.assertEqual(marks.strip_times(k, 100, 0, 1), [99.2, 99.84, 100.48])  # I-Bild für I-Bild
        r = marks.strip_times(k, 20, 15, 4)  # am Anfang: links fehlt etwas, die Mitte bleibt die Mitte
        self.assertEqual((r[:2], r[4]), ([None, None], 19.84))
        self.assertEqual(marks.strip_times(k, 639, 60, 2)[3:], [None, None])
        wide = [0.0, 10.0, 20.0, 30.0]  # seltene I-Bilder, kleiner Abstand: keines doppelt
        self.assertEqual(marks.strip_times(wide, 10, 1, 2), [None, 0.0, 10.0, 20.0, 30.0])
        self.assertEqual(marks.strip_times([5.0], 5, 0, 1), [None, 5.0, None])


class StandbilderVoraus(unittest.TestCase):
    """Schnittmarken-Dialog: I-Bild-Verzeichnis und Vorausberechnung der Bilder für die Knöpfe."""
    KEYS = [round(i * 0.64, 2) for i in range(2000)]  # I-Bilder alle 0,64 s

    def test_reihenfolge(self):
        o = frames.order_steps('+60')
        self.assertEqual(o[:5], [(60, 1), ('k', 1), ('k', -1), (1, 1), (1, -1)])
        self.assertEqual(frames.order_steps('-5')[:3], [(5, -1), ('k', -1), ('k', 1)])
        self.assertEqual(frames.order_steps('k+')[:2], [('k', 1), ('k', -1)])
        self.assertEqual(len(frames.order_steps(None)), 2 * len(frames.STEPS))

    def test_vorschau_zeitleiste(self):
        old, calls = (frames.render, keyindex.INDEX), []

        class Index:
            keys = self.KEYS

            def load(self, fn):
                return self.keys
        try:
            frames.render = lambda fn, t, before, keys=None, nice=0, near=False: calls.append((t, near)) or b'jpg'
            keyindex.INDEX = Index()
            f = frames.Frames(None, start=False)
            f.preview('/x', 10)
            f.preview('/x', 10.1)  # dasselbe I-Bild: aus dem Zwischenspeicher
            self.assertEqual(calls, [(9.6, True)])
            Index.keys = None  # ohne Verzeichnis: direkt an der Stelle, nicht als genaues Bild merken
            f.preview('/x', 20)
            self.assertEqual(calls[-1], (20.0, True))
            self.assertIsNone(f.cached(f.key('/x', 20, False)))
        finally:
            frames.render, keyindex.INDEX = old

    def test_bilderbogen(self):
        self.assertEqual([frames.finer(x) for x in (None, 240, 15, 1, 'k')], [30, 120, 5, 'k', 'k'])
        calls = []

        def small(fn, t, nice=0):
            calls.append(t)
            return None if t == 64.0 else b'b%.2f' % t
        f = frames.Frames(None, start=False)
        with mock.patch.object(frames, 'render_small', small), \
                mock.patch.object(frames, 'render', lambda *a, **k: b'gross'), \
                mock.patch.object(keyindex, 'INDEX', None):
            self.assertEqual((f.small('/x', 6.4), f.small('/x', 6.4)), (b'b6.40', b'b6.40'))
            self.assertEqual(f.small('/x', 64.0), b'gross')  # klappt es nicht: wie im Dialog
            f.get('/x', 12.8)
            self.assertEqual(f.small('/x', 12.8), b'gross')  # schon im Dialog gezeigt: sofort da
            self.assertEqual((calls, f.doing), ([6.4, 64.0], set()))  # nichts doppelt
        jobs = f.sheet_jobs('/x', self.KEYS, 64.0, '1')  # Vorausberechnung: Mitte zuerst, dann nach außen
        self.assertEqual([j[1] for j in jobs[:3]], [64.0, 63.36, 64.64])
        self.assertTrue(all(j[2] is None for j in jobs))

    def test_ziele_wie_im_browser(self):
        k = self.KEYS
        self.assertEqual(frames.snap_target(k, 64.0, 60), 124.16)   # nächstgelegenes I-Bild zu 124,0
        self.assertEqual(frames.snap_target(k, 64.0, 1), 65.28)    # 65,0 → 65,28 (näher als 64,64)
        wide = [0.0, 10.0, 20.0]                                    # großer Abstand: trotzdem weiter
        self.assertEqual(frames.snap_target(wide, 10.0, 1), 20.0)
        self.assertEqual(frames.snap_target(wide, 10.0, -1), 0.0)
        t = frames.targets(k, 64.0, 'k+')
        self.assertEqual(t[:3], [64.64, 63.36, 65.28])  # I-Bild vor, zurück, dann +1 s
        self.assertEqual(frames.images_for(k, 64.64), [(64.64, True), (64.64, False), (64.0, False), (65.28, False)])

    def test_ende_in_der_werbung(self):
        f = marks.end_before_ad
        self.assertEqual(f(1146, 4378, [[4320, 4378]]), 4320)  # Werbung bis ans Ende
        self.assertEqual(f(1146, 4378, [[4320, 4600]]), 4320)  # … und darüber hinaus
        self.assertEqual(f(1146, 4378, [[4200, 4340]]), 4200)  # 38 s davor zu Ende
        self.assertEqual(f(1146, 4378, [[4000, 4300]]), 4378)  # danach geht die Sendung noch weiter
        self.assertEqual(f(1146, 4378, [[4330, 4332]]), 4378)  # kurzer Fehlalarm
        self.assertEqual((f(None, 4378, []), f(1146, None, [[4320, 4378]])), (4378, None))

    def test_beginn_in_der_werbung(self):
        f = marks.start_after_ad
        self.assertEqual(f(971, [[983, 1078], [2000, 2300]]), 1078)  # 12 s nach dem Beginn: Beginn = Werbeende
        self.assertEqual(f(971, [[900, 1078]]), 1078)  # Beginn mitten im Block
        self.assertEqual(f(971, [[1040, 1200]]), 971)  # erst später: echte Unterbrechung
        self.assertEqual(f(971, [[1000, 1002]]), 971)  # kurzer Fehlalarm
        self.assertEqual((f(971, [[100, 900]]), f(None, [[0, 50]])), (971, None))

    def test_beginn_nur_nach_plan(self):
        f = marks.start_after_ad  # RTL: Signal 15:02, Werbung bis 14:35
        self.assertEqual(f(902, [[484, 875]], True), 875)
        self.assertEqual(f(902, [[484, 875]]), 902)  # genaues Signal (ZDF, arte …): bleibt
        self.assertEqual(f(902, [[484, 800]], True), 902)  # zu lange davor
        self.assertEqual(f(902, [[850, 875]], True), 902)  # kurzer Fehlalarm
        self.assertEqual(f(902, [[484, 875], [910, 1000]], True), 1000)  # Werbung danach geht vor

    def test_vorschlag_auf_ibilder(self):
        orig = marks.keyframes
        marks.keyframes = lambda fn, t, base, window=8: [k for k in self.KEYS if abs(k - t) <= window]
        orig_base = marks.file_base
        marks.file_base = lambda fn: 0.0
        try:  # Werbung 100,0–200,0: Beginn aufs I-Bild davor (99,84), Ende aufs I-Bild danach (200,32)
            r = marks.suggest_keys('x', {'ads': [[100.0, 200.0]], 'start': 10.0, 'end': 300.0})
        finally:
            marks.keyframes, marks.file_base = orig, orig_base
        self.assertEqual(r, {'start': 10.24, 'end': 299.52, 'ads': [[99.84, 200.32]]})

    def test_verzeichnis(self):
        with tempfile.TemporaryDirectory() as d:
            fn = os.path.join(d, 'a.ts')
            with open(fn, 'wb') as f:
                f.write(b'x' * 100)
            idx = keyindex.KeyIndex.__new__(keyindex.KeyIndex)
            idx.folder, idx.lock, idx.mem, idx.busy, idx.queue = d, threading.Lock(), {}, set(), []
            with open(idx.file(fn), 'w') as f:
                json.dump({'stamp': keyindex.stamp(fn), 'keys': self.KEYS}, f)
            keys = idx.load(fn)
            self.assertEqual(keyindex.window(keys, 10.0, 1), [9.6, 10.24, 10.88])
            with open(fn, 'ab') as f:  # Datei verändert (geschnitten/ersetzt): Verzeichnis gilt nicht mehr
                f.write(b'y')
            self.assertIsNone(idx.load(fn))


class FavoritAusschluss(unittest.TestCase):
    """Ausschluss-Begriffe: Sendungen mit einem davon zählen nicht (wie der Suchtext: Wort oder Regex)."""
    def match(self, item, title, desc=''):
        fav = favorites.Favorites.__new__(favorites.Favorites)
        e = {'eventId': 1, 'title': title, 'description': desc, 'channelUuid': 'c', 'start': 0, 'stop': 3600}
        return fav.matcher(dict({'fulltext': True}, **item), [])(e)

    def test_ausschluss(self):
        it = {'term': 'Tom Hanks', 'exclude': ['Forrest Gump', 'Cast Away']}
        self.assertTrue(self.match(it, 'Philadelphia', 'Mit Tom Hanks'))
        self.assertFalse(self.match(it, 'Forrest Gump', 'Mit Tom Hanks'))
        self.assertFalse(self.match(it, 'Cast Away – Verschollen', 'Mit Tom Hanks'))
        self.assertTrue(self.match({'term': 'Tom Hanks', 'exclude': ''}, 'Forrest Gump', 'Mit Tom Hanks'))

    def test_felder_einzeln(self):
        """Volltext: Felder einzeln – $ meint das Ende des Titels (bzw. jedes Feldes), nicht des ganzen Textes."""
        it = {'term': 'Show name$', 'regex': True}
        self.assertTrue(self.match(it, 'Die Show name', 'Eine Beschreibung'))
        self.assertFalse(self.match(it, 'Show name extra', 'Beschreibung'))

    def test_regex(self):
        it = {'term': 'Hanks', 'regex': True, 'exclude': '^Wiederholung'}
        self.assertFalse(self.match(it, 'Wiederholung: Big', 'Tom Hanks'))
        self.assertTrue(self.match(it, 'Big', 'Mit Tom Hanks, Wiederholung'))  # ^ gilt je Feld: hier nicht am Anfang
        self.assertFalse(self.match(it, 'Big', 'Wiederholung mit Tom Hanks'))  # Beschreibung beginnt damit
        with self.assertRaises(Exception):
            favorites.compile_excludes({'regex': True, 'exclude': ['a', '(kaputt']}, strict=True)
        # als Liste gespeichert: ein Komma im Ausdruck stört nicht
        it = {'term': 'Hanks', 'regex': True, 'exclude': [r'^Folge \d{1,3}$', 'Wiederholung']}
        self.assertFalse(self.match(dict(it, fulltext=False), 'Folge 12'))
        self.assertEqual(favorites.exclude_list('a{1,3}'), ['a{1,3}'])  # ein Text = ein Begriff, Komma trennt nicht


if __name__ == '__main__':
    unittest.main()

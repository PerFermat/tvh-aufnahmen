"""Schnittmarken einer Aufnahme: Beginn und Ende der Sendung und Werbeblöcke – nur markiert, die Datei bleibt
unverändert. Beim Abspielen und Herunterladen lässt sich wählen, ob sie gelten.

Hat eine Aufnahme Schnittmarken, gelten nur diese – die automatisch erkannte Werbung (ads.py) wird für sie
nicht mehr berücksichtigt. Zeiten in Sekunden ab Dateianfang (wie bei comskip und beim Abspielen).
Gespeichert in der Konfiguration („marks“, je Aufnahme-UUID) – damit sind sie in der Einstellungssicherung dabei.

Geschnitten wird mit part_cmd: ffmpeg holt die Teile ohne Neukodieren heraus (Kopiermodus, die Schnitte liegen
damit auf dem Schlüsselbild davor) und hängt sie als ein MPEG-TS aneinander – siehe cutter.py."""
import base64
import bisect
import functools
import json
import os
import re
import subprocess
import threading
import time

from . import idle, keyindex
from .ads import probe
from .files import file_exists
from .i18n import _
from .posters import EPG_YEAR
from .seasons import episode_name
from .tvh import entry_info

MAX_ADS = 50


def clean(req, duration=0):
    """Schnittmarken prüfen: start/end (oder None), ads als [[Beginn, Ende], …] – sortiert, ohne Überlappung."""
    def num(v):
        if v in (None, ''):
            return None
        v = float(v)
        if v < 0 or (duration and v > duration + 5):
            raise ValueError(_('srv.marks_range'))
        return round(v, 2)
    start, end = num(req.get('start')), num(req.get('end'))
    if start is not None and end is not None and end <= start:
        raise ValueError(_('srv.marks_order'))
    ads = []
    for pair in req.get('ads') or []:
        a, b = num(pair[0]), num(pair[1])
        if a is None or b is None or b <= a:
            raise ValueError(_('srv.marks_ad'))
        ads.append([a, b])
    ads.sort()
    for (a1, b1), (a2, b2) in zip(ads, ads[1:]):
        if a2 < b1:
            raise ValueError(_('srv.marks_overlap'))
    if len(ads) > MAX_ADS:
        raise ValueError(_('srv.marks_ad'))
    return {'start': start, 'end': end, 'ads': ads}


def keep_parts(marks, duration):
    """Teile, die übrig bleiben: von Beginn bis Ende ohne die Werbeblöcke, als [[von, bis], …]."""
    t, stop = marks.get('start') or 0.0, marks.get('end') or duration
    out = []
    for a, b in marks.get('ads') or []:
        if b <= t or a >= stop:
            continue
        if a > t + 0.5:
            out.append([t, min(a, stop)])
        t = max(t, b)
    if stop > t + 0.5:
        out.append([t, stop])
    return out


def skip_blocks(marks, duration):
    """Was beim Abspielen übersprungen wird: alles außer keep_parts (vor dem Beginn, Werbung, nach dem Ende)."""
    out, t = [], 0.0
    for a, b in keep_parts(marks, duration):
        if a > t + 0.5:
            out.append([round(t, 2), round(a, 2)])
        t = b
    if duration and duration > t + 0.5:
        out.append([round(t, 2), round(duration, 2)])
    return out


class Marks:
    def __init__(self, app):
        self.app = app

    def all(self):
        """Alle Marken; fehlt bei älteren die Lage auf den I-Bildern (snap, für den Player) oder ist sie nach einer
        älteren Regel berechnet (SNAP_VERSION), wird sie einmal nachgetragen."""
        allm = dict(self.app.cfg.get('marks') or {})
        missing = [u for u, m in allm.items() if 'snap' not in m or m.get('snap_v') != SNAP_VERSION]
        if missing:
            for u in missing:
                try:
                    fn = rec_file(self.app, u)['filename']
                    allm[u] = dict(allm[u], snap=snap_marks(fn, allm[u], probe(fn)[0]), snap_v=SNAP_VERSION)
                except ValueError:
                    allm[u] = dict(allm[u], snap_v=SNAP_VERSION)  # Aufnahme weg – nicht bei jedem Aufruf neu
                except OSError:
                    pass  # TVHeadend nicht erreichbar – beim nächsten Mal
            self.app.change(marks=allm)
        return allm

    def get(self, uuid):
        return self.all().get(uuid)

    def save(self, uuid, req, duration=0):
        if not re.fullmatch(r'[0-9a-f]{32}', uuid or ''):
            raise ValueError(_('srv.bad_id'))
        m = clean(req, duration)
        allm = self.all()
        if m['start'] is None and m['end'] is None and not m['ads']:
            allm.pop(uuid, None)  # nichts mehr markiert = wie ohne Bearbeitung
        else:
            try:
                fn = rec_file(self.app, uuid)['filename']
                m['snap'], m['snap_v'] = snap_marks(fn, m, duration or probe(fn)[0]), SNAP_VERSION
            except (ValueError, OSError):
                pass
            allm[uuid] = m
        self.app.change(marks=allm)
        if getattr(self.app, 'learn', None):
            self.app.learn.note(uuid, m) if uuid in allm else self.app.learn.forget(uuid)
        return {'marks': allm.get(uuid)}

    def delete(self, uuid, user=False):
        """user: vom Nutzer verworfen – dann zählen sie auch nicht mehr als gelernt (nach dem Schneiden schon)."""
        if user and getattr(self.app, 'learn', None):
            self.app.learn.forget(uuid)
        allm = self.all()
        allm.pop(uuid, None)
        self.app.change(marks=allm)
        return {'marks': None}


@functools.lru_cache(maxsize=1)
def can_drop():
    """Kann dieses ffmpeg einzelne Bilder beim Kopieren weglassen (ab 5.0)?"""
    try:
        out = subprocess.run(['ffmpeg', '-hide_banner', '-h', 'bsf=noise'], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return ' -drop ' in out


SEEK_BEFORE = 1.0  # so weit vor dem I-Bild ansetzen (es steht in der Datei bis ½ s früher, als es gezeigt wird)
READ_AFTER = 5.0  # so weit hinter dem Ende weiterlesen: der Ton steht in der Datei etwas später als das Bild


def part_input(fn, a, b):
    """Eingabe für part_cmd: ab a, gelesen wird höchstens bis kurz hinter b (concat mit outpoint). Mit -ss/-t allein
    liest ffmpeg so lange weiter, bis auch die Untertitelspur ein Paket hinter dem Ende hat – bei Sendern, die fast
    nie Untertitel senden, bis ans Dateiende. inpoint liegt knapp vor dem Dateianfang (nur mit beiden kann concat
    springen), die Zeiten beginnen dort bei 0. -seek_timestamp: genau diese Zeiten nehmen – sonst zählt ffmpeg ab dem
    ersten Paket, das es findet, und das ist nicht immer dasselbe wie in file_base.
    Die kleine Liste steht als data:-Adresse gleich im Aufruf."""
    base = file_base(fn)
    text = "ffconcat version 1.0\nfile 'file:%s'\ninpoint %.6f\noutpoint %.6f\n" % (
        os.path.abspath(fn).replace("'", "'\\''"), base - 1, base + b + READ_AFTER)
    return ['-protocol_whitelist', 'file,data', '-f', 'concat', '-safe', '0',
            '-seek_timestamp', '1', '-ss', '%.3f' % (a + 1),
            '-i', 'data:text/plain;base64,' + base64.b64encode(text.encode()).decode()]


def key_lead(fn, t):
    """Wie viel früher das I-Bild bei t in der Datei steht, als es gezeigt wird (pts − dts, je nach Sender 0–½ s)."""
    base = file_base(fn)
    try:
        out = subprocess.run(['ffprobe', '-v', 'quiet', '-select_streams', 'v:0', '-read_intervals',
                              '%.3f%%+3' % max(0.0, base + t - 1.5), '-show_entries', 'packet=pts_time,dts_time,flags',
                              '-of', 'csv=p=0', fn], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        out = ''
    for line in out.splitlines():
        x = line.split(',')
        if len(x) > 2 and 'K' in x[2] and 'N/A' not in x[:2] and abs(float(x[0]) - base - t) < 0.02:
            return max(0.0, float(x[0]) - float(x[1]))
    return None


def part_cmd(fn, a, b, offset, nice=10):
    """ffmpeg für einen Teil, ohne Neukodieren: vom I-Bild a bis vor das I-Bild b (snap_parts) – nur Bild, Ton und
    Untertitel (DVB-Aufnahmen haben z. B. noch einen EPG-Datenstrom, den ffmpeg nicht kopieren kann). Die Zeitstempel
    laufen über alle Teile fort (offset), damit Spieler die Datei als ein Stück sehen und darin springen können.

    Bilder stehen nicht in der Reihenfolge in der Datei, in der sie gezeigt werden: Hinter dem I-Bild a kommen noch
    welche, die davor gehören (Werbung), und vor b steht das I-Bild schon früher. Deshalb wird etwas früher angesetzt
    und genau ausgesiebt: alles vor a, und beim Bild alles, was in der Datei ab dem I-Bild b steht."""
    drop, early, length = [], 0.0, b - a
    if can_drop():
        early = min(SEEK_BEFORE, a) if a > 0.5 else 0.0
        first = 'lt(pts*tb\\,%.3f)' % (early - 0.01) if early else ''
        lead = key_lead(fn, b)
        last = '' if lead is None else 'gte(dts*tb\\,%.3f)' % (early + length - lead - 0.005)
        if first or last:
            drop += ['-bsf:v', 'noise=drop=' + '+'.join(x for x in (first, last) if x)]
        if first:
            drop += ['-bsf:a', 'noise=drop=' + first, '-bsf:s', 'noise=drop=' + first]
    else:  # ffmpeg vor 5.0: so gut es geht
        a, length = a + SNAP_AFTER if a > 0.5 else a, length - END_BEFORE
    return ['nice', '-n', str(nice), 'ffmpeg', '-v', 'error', *part_input(fn, a - early, b),
            '-t', '%.3f' % (early + length), '-map', '0:v', '-map', '0:a', '-map', '0:s?', '-c', 'copy', *drop,
            '-output_ts_offset', '%.3f' % (offset - early), '-f', 'mpegts', 'pipe:1']


def keyframes(fn, t, base, window=8):
    """Zeiten der Schlüsselbilder (I-Bilder) um t herum, Sekunden ab Dateianfang. base: Zeitstempel des
    Dateianfangs (probe). Aus dem I-Bild-Verzeichnis (keyindex), sonst wird ein kurzes Stück der Datei gelesen."""
    idx = keyindex.INDEX.load(fn) if keyindex.INDEX else None
    if idx is not None:
        return keyindex.window(idx, t, window)
    try:
        out = subprocess.run(['ffprobe', '-v', 'quiet', '-select_streams', 'v:0', '-read_intervals',
                              '%.3f%%+%d' % (max(0.0, base + t - window), 2 * window),
                              '-show_entries', 'packet=pts_time,flags', '-of', 'csv=p=0', fn],
                             capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    keys = []
    for line in out.splitlines():
        p = line.split(',')
        if len(p) >= 2 and 'K' in p[1] and p[0] not in ('', 'N/A'):
            keys.append(round(float(p[0]) - base, 3))
    return sorted(set(keys))


SNAP_AFTER = 0.02  # s hinter dem Schlüsselbild ansetzen (weniger als ein Bild) – sonst nähme ffmpeg das davor
END_BEFORE = 0.25  # nur für ffmpeg vor 5.0 (part_cmd): so weit vor dem I-Bild aufhören, damit nichts dahinter mitkommt
PLAY_END_BEFORE = 0.01  # Player: so kurz vor dem I-Bild anhalten bzw. springen
SNAP_VERSION = 3  # 3: beide Schnittarten genau am I-Bild der Marke (cut_key)
BASES = {}  # (Datei, Änderungszeit) → Zeitstempel des Dateianfangs – ffprobe nicht bei jedem Schritt


def file_base(fn):
    key = (fn, os.path.getmtime(fn))
    if key not in BASES:
        if len(BASES) > 50:
            BASES.clear()
        BASES[key] = probe(fn)[2]
    return BASES[key]


def first_key(keys, t):
    """Das I-Bild, an dem bei einer Marke t geschnitten wird: das erste ab t (bis 0,02 s davor gilt als „auf“ dem
    I-Bild) – liegt die Marke auf einem I-Bild (Normalfall, Sprünge landen dort), genau dieses."""
    at = [k for k in keys if k >= t - 0.02]
    return at[0] if at else t


def strip_times(keys, t, step, n):
    """Stellen für den Bilderbogen: das I-Bild an t und je n links und rechts im Abstand step Sekunden (0 = I-Bild für
    I-Bild), jede auf dem nächstgelegenen I-Bild und keine doppelt. Vor dem Anfang und nach dem Ende: None."""
    def near(x):
        i = bisect.bisect_left(keys, x)
        return min((j for j in (i - 1, i) if 0 <= j < len(keys)), key=lambda j: abs(keys[j] - x))
    mid = near(t)
    out = {0: mid}
    for d in (-1, 1):
        last = mid
        for i in range(1, n + 1):
            x = keys[mid] + d * i * step
            k = last + d if not step or not keys[0] - step / 2 <= x <= keys[-1] + step / 2 else near(x)
            k = min(k, last - 1) if d < 0 else max(k, last + 1)
            if not 0 <= k < len(keys) or step and not keys[0] - step / 2 <= x <= keys[-1] + step / 2:
                break
            out[d * i] = last = k
    return [keys[out[i]] if i in out else None for i in range(-n, n + 1)]


def strip(fn, t, step, n):
    """Bilderbogen im Schnittmarken-Dialog. near: ohne I-Bild-Verzeichnis nur ungefähre Stellen (das Bild ist das
    I-Bild davor) – bei kleinen Abständen wird dafür ein kurzes Stück der Datei gelesen."""
    n = max(1, min(n, 24))
    keyindex.build_async(fn, True)
    keys = keyindex.INDEX.load(fn) if keyindex.INDEX else None
    span = int(n * (step or 2)) + 4
    if not keys and span <= 40:
        keys = keyframes(fn, t, file_base(fn), span)
    if keys:
        return {'times': strip_times(keys, t, step, n), 'near': False}
    end = probe(fn)[0]
    times = [round(t + i * step, 2) for i in range(-n, n + 1)]
    return {'times': [x if 0 <= x < end - 1 else None for x in times], 'near': True}


def keyframes_around(fn, t):
    """Schlüsselbild an/vor t, das nächste danach (für die Sprungknöpfe) und „cut“: das I-Bild, an dem bei einer
    Marke hier geschnitten wird (links im Dialog das Bild davor, rechts dieses)."""
    keyindex.build_async(fn, True)  # fehlt das I-Bild-Verzeichnis noch (ältere Aufnahme), im Hintergrund anlegen
    keys = keyframes(fn, t, file_base(fn))
    prev = [k for k in keys if k <= t + 0.02]
    nxt = [k for k in keys if k > t + 0.02]
    cut = first_key(keys, t)
    out = {'prev': prev[-1] if prev else max(0.0, t), 'next': nxt[0] if nxt else t, 'cut': cut}
    before = [k for k in keys if k < cut - 0.02]  # für das Bild im Bild: ein I-Bild weiter links bzw. rechts
    after = [k for k in keys if k > cut + 0.02]
    if before:
        out['before'] = before[-1]
    if after:
        out['after'] = after[0]
    return out


def cut_key(fn, t):
    return keyframes_around(fn, t)['cut']


EDGE_AD = 60  # so nah am erkannten Beginn oder Ende gehört eine Werbung zur Pause davor bzw. danach (Sekunden)


PLAN_DIFF = 6  # so nah (Sekunden) am geplanten Beginn: der Sender schaltet sein Signal nur nach Plan um


def start_after_ad(start, ads, plan=False):
    """Fängt gleich nach dem erkannten Beginn eine Werbung an (oder läuft sie dort schon), liegt der Beginn noch in der
    Werbepause vor der Sendung: Dann beginnt sie erst am Werbeende. Der Block muss länger sein als das Stück davor –
    sonst fiele wegen eines kurzen Fehlalarms der echte Anfang weg.
    plan: Der Beginn ist nur der geplante (RTL, SAT.1 …). Hört kurz davor eine längere Werbung auf, beginnt die
    Sendung schon dort, sonst fehlte ihr Anfang. Wie startAfterAd in player.js."""
    if start is None:
        return None
    late = [b for a, b in ads if a <= start + EDGE_AD and b > start and b - a > a - start]
    early = [b for a, b in ads if start - EDGE_AD <= b <= start and b - a >= EDGE_AD] if plan else []
    return max(late or early or [start])


def end_before_ad(start, end, ads):
    """Gegenstück: Reicht eine Werbung bis (fast) ans erkannte Ende, war die Sendung schon am Werbebeginn zu Ende."""
    if end is None:
        return None
    return min([end] + [a for a, b in ads if (start or 0) < a < end and b >= end - EDGE_AD and b - a > end - b])


def suggest_keys(fn, req):
    """Vorschlag (erkannte Werbung, Vor-/Nachlauf) auf I-Bilder legen, so dass keine Werbung übrig bleibt:
    Werbebeginn und Ende auf das I-Bild an/vor der Stelle (lieber ein paar Bilder Film zu wenig), Werbeende und
    Beginn auf das I-Bild an/nach der Stelle (cut_key)."""
    keys = {}

    def ks(t):
        if t not in keys:
            keys[t] = keyframes(fn, t, file_base(fn))
        return keys[t]

    def before(t):
        p = [k for k in ks(t) if k <= t + 0.02]
        return p[-1] if p else t

    def after(t):
        return first_key(ks(t), t)

    def num(v):
        return None if v in (None, '') else float(v)
    start, end = num(req.get('start')), num(req.get('end'))
    found = [(float(a), float(b)) for a, b in req.get('ads') or []]
    start = start_after_ad(start, found, bool(req.get('plan')))
    end = end_before_ad(start, end, found)
    ads = []
    for a, b in found:
        if start is not None and b <= start or end is not None and a >= end:
            continue
        a, b = before(a), after(b)
        if b > a:
            ads.append([a, b])
    return {'start': after(start) if start is not None else None, 'end': before(end) if end is not None else None,
            'ads': ads}


SUGGEST = {}  # (Datei, Stempel, Anfrage) → [Sperre, Zeit, Ergebnis]
SUGGEST_LOCK = threading.Lock()


def suggest(fn, req):
    """suggest_keys für den Dialog: Der fragt schon beim Öffnen – der Klick auf „Vorschlag übernehmen“ bekommt dann
    dasselbe Ergebnis oder wartet nur noch auf den Rest. Hintergrundarbeit an der Platte pausiert so lange."""
    key = json.dumps([fn, keyindex.stamp(fn), req.get('ads'), req.get('start'), req.get('end'), req.get('plan')])
    with SUGGEST_LOCK:
        for k in [k for k, v in SUGGEST.items() if v[1] and time.time() - v[1] > 600]:
            del SUGGEST[k]
        job = SUGGEST.setdefault(key, [threading.Lock(), 0, None])
    with job[0]:
        if job[2] is None:
            with idle.first():
                job[2] = suggest_keys(fn, req)
            job[1] = time.time()
        return job[2]


def snap_marks(fn, m, duration):
    """Die Marken so, wie geschnitten wird (siehe snap_parts) – für den Player: Beginn und Werbung-Ende knapp hinter
    das I-Bild der Marke (ffmpeg setzt am Schlüsselbild an/vor der Zeit an), Ende und Werbung-Beginn knapp davor.
    So zeigt die Wiedergabe mit „Bearbeitung berücksichtigen“ dasselbe wie der Schnitt."""
    def at(t, first):
        if t is None:
            return None
        if t <= 0.5 or t >= duration - 0.5:
            return t
        k = cut_key(fn, t)
        return round(min(k + SNAP_AFTER if first else k - PLAY_END_BEFORE, duration), 2)
    return {'start': at(m.get('start'), True), 'end': at(m.get('end'), False),
            'ads': [[at(a, False), at(b, True)] for a, b in m.get('ads') or []]}


def snap_parts(fn, parts, duration):
    """Geschnitten wird genau am I-Bild der Marke (cut_key) – so wie der Dialog es zeigt (links das Bild davor,
    rechts das I-Bild): Ein Teil beginnt mit dem I-Bild der Marke „Beginn“ bzw. „Werbung endet“ und hört vor dem
    I-Bild der Marke „Ende“ bzw. „Werbung beginnt“ auf (part_cmd). Dateianfang und -ende bleiben, wie sie sind."""
    out = []
    for a, b in parts:
        if a > 0.5:
            a = cut_key(fn, a)
        if b < duration - 0.5:
            b = cut_key(fn, b)
        if b - a > 0.5:
            out.append([round(a, 3), round(min(b, duration), 3)])
    return out


def step_keyframe(fn, t, direction):
    """Nächstes (direction > 0) bzw. vorheriges Schlüsselbild ab t – dort schneidet der Download genau."""
    keys = keyframes(fn, t, file_base(fn))
    if direction > 0:
        nxt = [k for k in keys if k > t + 0.02]
        return nxt[0] if nxt else t
    prev = [k for k in keys if k < t - 0.02]
    return prev[-1] if prev else t


def safe_name(s):
    """Für Dateinamen: keine Pfad- oder Sonderzeichen, Leerraum zusammengefasst."""
    return re.sub(r'\s+', ' ', re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', s or '')).strip(' .')


def file_names(rec, se=None):
    """Vorschläge für den Dateinamen beim Herunterladen, der beste zuerst. rec: Felder der Aufnahme
    (title, subtitle, description, channel, start, filename), se: (Staffel, Folge) oder None."""
    title = (rec.get('title') or '').strip()
    ep = episode_name({'title': title, 'subtitle': rec.get('subtitle')})
    day = time.strftime('%Y-%m-%d', time.localtime(rec.get('start') or time.time()))
    m = EPG_YEAR.search((rec.get('subtitle') or '') + '\n' + (rec.get('description') or ''))
    year = m.group(1) if m else ''
    ext = os.path.splitext(rec.get('filename') or '')[1] or '.ts'
    names = []
    if se:
        code = 'S%02dE%02d' % tuple(se)
        names += ['%s - %s - %s' % (code, title, ep) if ep else '%s - %s' % (code, title),
                  '%s - %s - %s' % (title, code, ep) if ep else '%s - %s' % (title, code),
                  '%s %s' % (title, code)]
    elif ep:
        names += ['%s - %s' % (title, ep), '%s - %s - %s' % (title, day, ep)]
    if year and not se and not ep:  # Film: Titel (Jahr)
        names.append('%s (%s)' % (title, year))
    names += ['%s - %s' % (title, day), '%s - %s - %s' % (title, rec.get('channel') or '', day)]
    names.append(os.path.splitext(os.path.basename(rec.get('filename') or ''))[0])
    out = []
    for n in names:
        n = safe_name(n)
        if n and n + ext not in out:
            out.append(n + ext)
    return out


def rec_file(app, uuid):
    e = entry_info(app.tvh, uuid)
    if not file_exists(e.get('filename')):
        raise ValueError(_('srv.file_not_found'))
    return e


def padding_marks(e, duration):
    """Beginn und Ende der Sendung in der Datei aus Vor- und Nachlauf: Die Datei beginnt bei start_real plus
    Aufwärmzeit (Tuner, ~30 s; aus Länge laut TVHeadend minus Dateilänge), die Sendung nach dem Vorlauf und
    dauert so lange wie im EPG. Ohne nennenswerten Vor-/Nachlauf None."""
    start, stop = int(e.get('start') or 0), int(e.get('stop') or 0)
    start_real, stop_real = int(e.get('start_real') or start), int(e.get('stop_real') or stop)
    warm = (stop_real - start_real) - duration
    warm = warm if 0 <= warm <= 120 else 30  # Aufnahme unterbrochen o. Ä.: Standard-Aufwärmzeit
    a = (start - start_real) - warm
    b = a + (stop - start)
    return {'start': round(a, 2) if a > 45 else None,
            'end': round(b, 2) if a + 60 < b < duration - 45 else None}


def programme_marks(app, uuid, e, duration):
    """Beginn und Ende der Sendung in der Datei: aus dem Sendersignal (programme.py), sonst aus Vor- und Nachlauf.
    plan: der Beginn ist nur der geplante (siehe start_after_ad)."""
    sig = app.programme.get(uuid, e, duration) if duration and getattr(app, 'programme', None) else None
    pad = padding_marks(e, duration)
    p = with_signal(pad, sig, int(e.get('stop') or 0) - int(e.get('start') or 0), duration)
    return dict(p, plan=None not in (p['start'], pad['start']) and abs(p['start'] - pad['start']) <= PLAN_DIFF
                and not (sig or {}).get('exact'))


def with_signal(pad, sig, length, duration):
    """padding_marks mit dem Sendersignal verbinden – wie recPad in player.js. Das Signal kann am Ende zu früh
    umschalten (im Abspann, selten einige Minuten vorher): Es endet frühestens nach der Länge laut EPG."""
    if not sig:
        return pad
    start = sig['start'] if sig['start'] is not None else pad['start']
    if sig['end'] is None:  # läuft bis zum Dateiende
        return {'start': start, 'end': None}
    end = max(sig['end'], sig['start'] + length if sig['start'] is not None else pad['end'] or 0)
    return {'start': start, 'end': round(end, 2) if end < duration - 5 else None}


def marks_info(app, uuid):
    """Für den Bearbeiten-Dialog: gespeicherte Marken, Länge der Datei, die automatisch erkannte Werbung und
    Beginn/Ende der Sendung laut Sendersignal oder Vor-/Nachlauf (beides nur als Vorschlag zum Übernehmen)."""
    e = rec_file(app, uuid)
    r = app.ads.results.get(uuid) if getattr(app, 'ads', None) else None
    duration = round(probe(e['filename'])[0], 2)
    return {'marks': app.marks.get(uuid), 'duration': duration,
            'detected': app.ads.blocks(r) if r else [], 'repeats': (r or {}).get('repeats') or [],
            'padding': programme_marks(app, uuid, e, duration)}


def auto_marks(app, uuid):
    """Ohne gespeicherte Marken: Schnittmarken aus der erkannten Werbung und Beginn/Ende der Sendung, auf I-Bilder gelegt
    wie „Vorschlag übernehmen“ (suggest_keys) – für den Download „ohne Werbung“. None, wenn es nichts zu schneiden
    gibt."""
    if app.marks.get(uuid):
        return None
    e = rec_file(app, uuid)
    r = app.ads.results.get(uuid) if getattr(app, 'ads', None) else None
    ads = app.ads.blocks(r) if r and not r.get('cut') else []
    duration = probe(e['filename'])[0]
    pad = programme_marks(app, uuid, e, duration) if duration else {'start': None, 'end': None}
    if not ads and pad['start'] is None and pad['end'] is None:
        return None
    m = suggest_keys(e['filename'], {'ads': ads, 'start': pad['start'], 'end': pad['end'],
                                      'plan': pad.get('plan')})
    return m if m['ads'] or m['start'] is not None or m['end'] is not None else None


def download_names(app, uuid):
    e = rec_file(app, uuid)
    rec = {'title': e.get('disp_title'), 'subtitle': e.get('disp_subtitle'), 'description': e.get('disp_description'),
           'channel': e.get('channelname'), 'start': e.get('start'), 'filename': e.get('filename')}
    m = re.search(r'(\d+)\D+(\d+)', e.get('episode_disp') or '')  # Staffel/Folge aus TVHeadend
    se = (int(m.group(1)), int(m.group(2))) if m else None
    if not se and getattr(app, 'seasons', None):
        se = app.seasons.episode(rec, want=True, urgent=True)
    saved = bool(app.marks.get(uuid))
    return {'names': file_names(rec, se), 'marks': saved, 'auto': not saved and auto_marks(app, uuid) is not None}

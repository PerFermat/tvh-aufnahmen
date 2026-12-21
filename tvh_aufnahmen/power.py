"""Stromverbrauch des Gesamtsystems – geschätzt, nicht gemessen.

Kein Rechner misst hier seinen Verbrauch an der Steckdose. Geschätzt wird darum:
  Rechner: Raspberry Pi 5 – Summe seiner inneren Spannungsschienen (PMIC, „vcgencmd pmic_read_adc“) × Wandler-
           verluste + Pauschale für das Ungemessene (RP1, Netzwerk, Lüfter); jeder andere Rechner – aus der CPU-Last
           zwischen einem Wert für Leerlauf und Volllast (je nach Modell vorbelegt, unter Einstellungen änderbar;
           eigene Werte gelten auch für den Pi 5)
  Platte: je Platte nach dem Anteil der Zeit mit Zugriffen zwischen Leerlauf und Betrieb, nach längerer Ruhe
          Standby (Festplatte oder SSD)
  Tuner:  je DVB-Tuner ein fester Wert – empfangend (mit LNB-Speisung) höher als ruhend
  Gesamt: geteilt durch den Wirkungsgrad des Netzteils.
Jede Minute (Jobs-Takt) wird die Leistung bestimmt und als Energie je Tag aufsummiert (Datei strom.json)."""
import glob
import json
import os
import re
import subprocess
import threading
import time

from .i18n import _

FILE = os.path.expanduser('~/.cache/tvh-aufnahmen/strom.json')
PI_FACTOR = 1.15        # Wandlerverluste der PMIC-Schienen bis zum 5-V-Eingang
PI_EXTRA = 1.2          # W: was die PMIC nicht misst (RP1 mit USB/Netzwerk, Lüfter)
# W je Platte: Betrieb (ständig Zugriffe), Leerlauf (dreht, keine Zugriffe), Standby (nach STANDBY_AFTER ohne
# Zugriff angenommen – ob sie wirklich schläft, lässt sich ohne Root-Rechte nicht abfragen). Dazwischen nach dem
# Anteil der Zeit mit Zugriffen (io_ticks). Werte für 2,5-Zoll-Festplatten bzw. SSDs.
HDD = (2.0, 0.7, 0.2)
SSD = (2.0, 0.3, 0.1)
STANDBY_AFTER = 900     # Sekunden ohne Zugriff
TUNER = (3.0, 0.5)      # W je DVB-Tuner: empfangend (mit LNB-Speisung) / ruhend
PSU = 0.88              # Wirkungsgrad des Netzteils (für PMIC-Werte, Platten und Tuner)
# Rechner ohne Messwerte: Leistung an der Steckdose in W (Leerlauf, Volllast) – ohne USB-Platten und Tuner
# – gesucht in Gerätemodell und Prozessorname; sparsame Mini-PCs (Celeron/Pentium/N-Serie) vor den übrigen PCs
MODELS = ((r'Raspberry Pi 5', (3.5, 10.0)), (r'Raspberry Pi 4', (3.0, 7.0)), (r'Raspberry Pi', (2.0, 5.0)),
          (r'Jasper Lake|Elkhart Lake|Gemini Lake|Apollo Lake|Alder Lake-N|Celeron|Pentium Silver|\bN[1-3]\d\d\b|'
           r'\bN[4-6]\d{3}\b|Atom', (6.0, 20.0)),
          (r'\bNUC|Mac ?mini', (8.0, 45.0)))
ARM_DEFAULT, PC_DEFAULT = (3.0, 8.0), (15.0, 45.0)
MAX_GAP = 300           # Sekunden: längere Lücken (Dienst oder Rechner aus) zählen nur so lange
SAVE_EVERY = 600        # Sekunden zwischen zwei Schreibvorgängen (SD-Karte schonen)
KEEP_DAYS = 3 * 366


def pmic_watts(text):
    """Leistung der PMIC-Schienen aus der Ausgabe von „vcgencmd pmic_read_adc“ (Strom × Spannung je Schiene)."""
    amps, volts = {}, {}
    for name, kind, value in re.findall(r'(\w+)_([AV]) \w+\(\d+\)=([\d.]+)', text or ''):
        (amps if kind == 'A' else volts)[name] = float(value)
    return sum(a * volts[n] for n, a in amps.items() if n in volts)


def read_pmic():
    try:
        r = subprocess.run(['vcgencmd', 'pmic_read_adc'], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    w = pmic_watts(r.stdout) if not r.returncode else 0
    return w or None


def cpu_name():
    try:
        with open('/proc/cpuinfo') as f:
            return next((l.split(':', 1)[1].strip() for l in f if l.startswith('model name')), '')
    except OSError:
        return ''


def model_defaults(model, machine=None, cpu=None):
    """(Leerlauf, Volllast) in W für ein Gerätemodell (status.model) bzw. einen Prozessor ohne eigene Messwerte."""
    text = '%s %s' % (model or '', cpu_name() if cpu is None else cpu)
    for rx, v in MODELS:
        if re.search(rx, text):
            return v
    machine = machine or os.uname().machine
    return ARM_DEFAULT if machine.startswith(('arm', 'aarch')) else PC_DEFAULT


def cpu_ticks():
    """(alle, beschäftigt) Ticks aller Kerne aus /proc/stat."""
    try:
        with open('/proc/stat') as f:
            v = [int(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    return sum(v), sum(v) - sum(v[3:5])


def disks():
    """Platten: {Name: (Festplatte?, Zugriffszeit-Zähler in ms)} aus /sys/block (sdX, NVMe; nicht die SD-Karte)."""
    out = {}
    for d in glob.glob('/sys/block/sd*') + glob.glob('/sys/block/nvme*'):
        try:
            with open(d + '/queue/rotational') as f:
                rot = f.read().strip() == '1'
            with open(d + '/stat') as f:
                ticks = int(f.read().split()[9])  # io_ticks: Zeit mit laufenden Zugriffen
        except (OSError, ValueError, IndexError):
            continue
        out[os.path.basename(d)] = (rot, ticks)
    return out


def tuner_counts(tvh):
    """(alle, empfangende) DVB-Tuner dieses Rechners – IPTV- und SAT>IP-Eingänge zählen nicht (die Tuner stecken
    dann in einem anderen Gerät, z. B. der FRITZ!Box)."""
    try:
        inputs = tvh.call('status/inputs').get('entries', [])
    except (OSError, ValueError):
        return 0, 0
    dvb = [i for i in inputs if not str(i.get('input') or '').upper().startswith('IPTV')
           and 'SAT>IP' not in str(i.get('input') or '').upper()]
    return len(dvb), len([i for i in dvb if (i.get('subs') or 0) > 0 or (i.get('bps') or 0) > 0])


def disk_watts(vals, busy, quiet):
    """Eine Platte: busy = Anteil der Zeit mit Zugriffen (0–1), quiet = Sekunden seit dem letzten Zugriff."""
    on, idle, sleep = vals
    if busy <= 0 and quiet >= STANDBY_AFTER:
        return sleep
    return idle + (on - idle) * min(1.0, max(0.0, busy))


def estimate(pmic, disk_states, tuners, load=None, disk=None, tuner=None):
    """Geschätzte Leistung in W: {'total', 'host', 'disks', 'tuners', 'source'}. load: (Leerlauf, Volllast,
    Auslastung 0–1) – ohne PMIC-Werte oder mit eigenen Werten aus den Einstellungen; Steckdosenwerte, also ohne
    Netzteil-Aufschlag. disk_states: [(Festplatte?, Auslastung, Sekunden ohne Zugriff)] je Platte. disk/tuner:
    eigene Werte (Betrieb, Leerlauf, Standby) je Platte bzw. (empfangend, ruhend) je Tuner statt der Vorbelegung."""
    dw = sum(disk_watts(disk or (HDD if rot else SSD), busy, quiet) for rot, busy, quiet in disk_states)
    total, active = tuners
    tw = active * (tuner or TUNER)[0] + (total - active) * (tuner or TUNER)[1]
    if load:
        idle, full, busy = load
        host, source = idle + (full - idle) * min(1.0, max(0.0, busy)), 'load'
    else:
        host, source = ((pmic or 0) * PI_FACTOR + PI_EXTRA) / PSU, 'pmic'
    return {'total': round(host + (dw + tw) / PSU, 1), 'host': round(host, 1), 'disks': round(dw / PSU, 1),
            'tuners': round(tw / PSU, 1), 'source': source}


def day_key(ts):
    return time.strftime('%Y-%m-%d', time.localtime(ts))


def summarize(days, now):
    """Energie in kWh: heute, gestern, dieser Monat, dieses Jahr und – aus den letzten 30 vollständigen Tagen – der
    Durchschnitt je Tag und hochgerechnet aufs Jahr."""
    today = day_key(now)
    month, year = today[:7], today[:4]
    full = sorted(k for k in days if k < today)[-30:]
    first = min(days) if days else None
    if full and full[0] == first:  # der erste Tag war nur angebrochen (Zählung begann mittendrin)
        full = full[1:]
    avg = sum(days[k] for k in full) / len(full) / 1000 if full else None
    kwh = lambda keys: round(sum(days[k] for k in keys) / 1000, 3)  # noqa: E731
    return {'today': kwh([today] if today in days else []), 'yesterday': kwh([day_key(now - 86400)] if day_key(
                now - 86400) in days else []),
            'month': kwh([k for k in days if k.startswith(month)]), 'year': kwh([k for k in days if k.startswith(year)]),
            'avg_day': round(avg, 3) if avg is not None else None,
            'per_year': round(avg * 365, 1) if avg is not None else None, 'since': first}


class Power:
    def __init__(self, app, path=FILE):
        self.app, self.path = app, path
        self.lock = threading.Lock()
        try:
            with open(path) as f:
                self.days = {k: float(v) for k, v in (json.load(f).get('days') or {}).items()}
        except (OSError, ValueError, AttributeError):
            self.days = {}
        self.last = None      # Zeitpunkt der letzten Messung
        self.disks = {}       # Platte → (Festplatte?, io_ticks) der letzten Messung
        self.quiet = {}       # Platte → Zeitpunkt des letzten Zugriffs
        self.now = None       # letzte Schätzung (für den Status)
        self.cpu = cpu_ticks()
        self.model = None
        self.saved = time.time()

    def sample(self, now=None):
        now = now or time.time()
        d = disks()
        dt_ms = (now - self.last) * 1000 if self.last else 0
        states = []
        for name, (rot, ticks) in d.items():
            prev = self.disks.get(name)
            busy = (ticks - prev[1]) / dt_ms if prev and dt_ms > 0 else 0.0
            if busy > 0 or name not in self.quiet:  # beim Start: als eben benutzt annehmen
                self.quiet[name] = now
            states.append((rot, busy, now - self.quiet[name]))
        c = cpu_ticks()
        busy = (c[1] - self.cpu[1]) / (c[0] - self.cpu[0]) if c and self.cpu and c[0] > self.cpu[0] else 0.0
        self.cpu = c
        own = self.values()
        pmic = None if own['own'] else read_pmic()
        load = None if pmic else (own['idle'], own['full'], busy)
        w = estimate(pmic, states, tuner_counts(self.app.tvh), load, own['disk'], own['tuner'])
        with self.lock:
            if self.last:
                dt = min(MAX_GAP, max(0.0, now - self.last))
                k = day_key(now)
                self.days[k] = self.days.get(k, 0.0) + w['total'] * dt / 3600  # Wh
            self.last, self.disks, self.now = now, d, w
            if now - self.saved >= SAVE_EVERY:
                self.save()

    def save(self):
        keep = sorted(self.days)[-KEEP_DAYS:]
        self.days = {k: self.days[k] for k in keep}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + '.tmp', 'w') as f:
                json.dump({'days': {k: round(v, 1) for k, v in self.days.items()}}, f)
            os.replace(self.path + '.tmp', self.path)
        except OSError:
            pass
        self.saved = time.time()

    def values(self):
        """Eigene Werte (Einstellungen) oder die Vorbelegung: Rechner Leerlauf/Volllast (je Modell), je Platte und
        je Tuner aktiv/ruhend. disk/tuner: None = Vorbelegung (Platte je nach Art: Festplatte oder SSD)."""
        if self.model is None:
            from .status import model
            self.model = model()
        auto = model_defaults(self.model)
        p = self.app.cfg.get('power') or {}
        own = bool(p.get('idle') and p.get('full'))
        idle, full = (float(p['idle']), float(p['full'])) if own else auto
        group = lambda *ks: tuple(float(p[k]) for k in ks) if all(p.get(k) is not None for k in ks) else None  # noqa: E731
        return {'own': own, 'idle': idle, 'full': full, 'auto': auto, 'model': self.model,
                'disk': group('disk_on', 'disk_off', 'disk_sleep'), 'tuner': group('tuner_on', 'tuner_off'),
                'standby_after': STANDBY_AFTER}

    def settings(self):
        """Für die Einstellungen: die Werte, dazu was erkannt wurde (Messwerte, Platten, Tuner)."""
        d = disks()
        types = {rot for rot, _t in d.values()}
        return dict(self.values(), pmic=read_pmic() is not None, disk_auto=HDD if True in types or not types else SSD,
                    tuner_auto=TUNER, disks=len(d), tuners=tuner_counts(self.app.tvh)[0])

    def configure(self, req):
        """Je Gruppe: alle leer = Vorbelegung, sonst alle angeben, absteigend (Platte und Tuner auch 0 W, z. B. Tuner
        in der FRITZ!Box)."""
        def num(k):
            v = req.get(k)
            return None if v in (None, '') else float(v)
        out = {}
        idle, full = num('idle'), num('full')
        if idle is not None or full is not None:
            if idle is None or full is None or not 0 < idle <= full <= 2000:
                raise ValueError(_('srv.power_bad'))
            out.update(idle=idle, full=full)
        for keys in (('disk_on', 'disk_off', 'disk_sleep'), ('tuner_on', 'tuner_off')):
            vals = [num(k) for k in keys]
            if all(v is None for v in vals):
                continue
            if any(v is None for v in vals) or not 200 >= vals[0] >= vals[1] >= vals[-1] >= 0:
                raise ValueError(_('srv.power_bad'))
            out.update(dict(zip(keys, vals)))
        self.app.change(power=out)
        return self.settings()

    def summary(self):
        with self.lock:
            return dict(summarize(dict(self.days), time.time()), now=self.now)

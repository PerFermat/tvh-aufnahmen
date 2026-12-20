"""Stromverbrauch des Gesamtsystems – geschätzt, nicht gemessen.

Der Raspberry Pi 5 misst nur seine inneren Spannungsschienen (PMIC, „vcgencmd pmic_read_adc“), nicht den Strom am
5-V-Eingang, und USB-Platten und Tuner gar nicht. Geschätzt wird darum:
  Pi:     Summe der PMIC-Schienen × Wandlerverluste + Pauschale für das Ungemessene (RP1, Netzwerk, Lüfter)
  Platte: je USB-Platte ein fester Wert – mit Zugriffen seit der letzten Messung höher (Festplatte oder SSD)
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

FILE = os.path.expanduser('~/.cache/tvh-aufnahmen/strom.json')
PI_FACTOR = 1.15        # Wandlerverluste der PMIC-Schienen bis zum 5-V-Eingang
PI_EXTRA = 1.2          # W: was die PMIC nicht misst (RP1 mit USB/Netzwerk, Lüfter)
PI_DEFAULT = 4.0        # W: Pi ohne PMIC-Werte (kein Pi 5 oder vcgencmd fehlt)
HDD = (4.0, 1.5)        # W je USB-Festplatte: mit Zugriffen / ohne (Stillstand nicht erkennbar – Mittelwert)
SSD = (2.0, 0.5)        # W je USB-SSD
TUNER = (3.0, 0.5)      # W je DVB-Tuner: empfangend (mit LNB-Speisung) / ruhend
PSU = 0.88              # Wirkungsgrad des Netzteils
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


def disks():
    """USB-Platten: {Name: (Festplatte?, Zugriffszeit-Zähler in ms)} aus /sys/block (sdX)."""
    out = {}
    for d in glob.glob('/sys/block/sd*'):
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
    """(alle, empfangende) DVB-Tuner – IPTV-Eingänge zählen nicht."""
    try:
        inputs = tvh.call('status/inputs').get('entries', [])
    except (OSError, ValueError):
        return 0, 0
    dvb = [i for i in inputs if not str(i.get('input') or '').upper().startswith('IPTV')]
    return len(dvb), len([i for i in dvb if (i.get('subs') or 0) > 0 or (i.get('bps') or 0) > 0])


def estimate(pmic, disk_now, disk_before, tuners):
    """Geschätzte Leistung in W: {'total', 'pi', 'disks', 'tuners'}."""
    pi = pmic * PI_FACTOR + PI_EXTRA if pmic else PI_DEFAULT
    dw = 0.0
    for name, (rot, ticks) in disk_now.items():
        busy = name in disk_before and ticks != disk_before[name][1]
        dw += (HDD if rot else SSD)[0 if busy else 1]
    total, active = tuners
    tw = active * TUNER[0] + (total - active) * TUNER[1]
    return {'total': round((pi + dw + tw) / PSU, 1), 'pi': round(pi, 1), 'disks': round(dw, 1), 'tuners': round(tw, 1)}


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
        self.disks = {}
        self.now = None       # letzte Schätzung (für den Status)
        self.saved = time.time()

    def sample(self, now=None):
        now = now or time.time()
        d = disks()
        w = estimate(read_pmic(), d, self.disks, tuner_counts(self.app.tvh))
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

    def summary(self):
        with self.lock:
            return dict(summarize(dict(self.days), time.time()), now=self.now)

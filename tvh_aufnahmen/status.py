"""Status-Seite: Tuner mit Signal, laufende Aufnahmen und Streams, Zustand des Rechners."""
import glob
import os
import re
import socket
import threading
import time

from . import __version__
from .state import disk_info
from .tvh import running_recordings

STARTED = time.time()


def read(path, default=''):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def level(value, scale):
    """Signal/SNR von TVHeadend: Skala 1 = relativ (0–65535), 2 = absolut in 1/1000 (dB bzw. dBm)."""
    if scale == 1:
        return {'pct': round(value / 65535 * 100), 'text': '%d %%' % round(value / 65535 * 100)}
    if scale == 2:
        return {'db': value / 1000, 'text': '%.1f dB' % (value / 1000)}
    return None


def tuners(tvh):
    out = []
    for i in tvh.call('status/inputs').get('entries', []):
        out.append({'name': i.get('input') or '', 'stream': i.get('stream') or '', 'subs': i.get('subs') or 0,
                    'signal': level(i.get('signal') or 0, i.get('signal_scale')),
                    'snr': level(i.get('snr') or 0, i.get('snr_scale')),
                    'ber': i.get('ber') or 0, 'unc': i.get('unc') or 0, 'cc': i.get('cc') or 0, 'te': i.get('te') or 0,
                    'kbps': round((i.get('bps') or 0) / 1000)})
    return out


def model():
    """Gerätemodell: auf ARM-Boards (Raspberry Pi u. a.) aus dem Device-Tree, auf PCs aus DMI –
    Platzhalter der Hersteller („To Be Filled By O.E.M.“, „System Product Name“) zählen nicht."""
    m = read('/proc/device-tree/model').strip('\x00\n ')
    if m:
        return m
    vendor, product = read('/sys/class/dmi/id/sys_vendor').strip(), read('/sys/class/dmi/id/product_name').strip()
    junk = re.compile(r'o\.?e\.?m|filled|system (product|manufacturer)|default string|not specified|^$', re.I)
    parts = [p for p in (vendor, product) if not junk.search(p)]
    return ' '.join(parts)


def proc_ticks():
    """CPU-Zeit (Ticks) aller Prozesse: pid → (Name, Elternprozess, eigene Zeit + Zeit beendeter Kindprozesse)."""
    out = {}
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        st = read('/proc/%s/stat' % pid)
        name, _, rest = st.partition(' (')[2].rpartition(') ')
        f = rest.split()
        if len(f) > 14:
            out[int(pid)] = (name, int(f[1]), sum(int(x) for x in f[11:15]))
    return out


def cpu_sample():
    """Momentaufnahme: Ticks des ganzen Rechners (alle Kerne), von TVHeadend und von dieser App samt ihren
    Kindprozessen (comskip, ffmpeg …)."""
    f = [int(x) for x in (read('/proc/stat').splitlines() or ['cpu 0'])[0].split()[1:]]
    idle = sum(f[3:5])  # idle + iowait
    procs = proc_ticks()
    kids, me = {}, os.getpid()
    for pid, (_n, ppid, _t) in procs.items():
        kids.setdefault(ppid, []).append(pid)
    mine, todo, by_name = 0, [me], {}
    while todo:
        pid = todo.pop()
        name, _p, t = procs.get(pid, ('', 0, 0))
        mine += t
        if pid != me:  # Kindprozesse nach Namen – für die einzelnen Arbeiten (comskip, ffmpeg)
            by_name[name] = by_name.get(name, 0) + t
        todo += kids.get(pid, [])
    tvh = sum(t for n, _p, t in procs.values() if n == 'tvheadend')
    return {'total': sum(f), 'busy': sum(f) - idle, 'tvh': tvh, 'app': mine, 'names': by_name}


CPU_LAST = {}  # letzte Momentaufnahme – die Status-Seite fragt alle 5 s, gemessen wird der Abstand dazwischen
CPU_LOCK = threading.Lock()


def cpu_now():
    """Aktuelle CPU-Auslastung in % des ganzen Rechners (alle Kerne = 100): gesamt, TVHeadend, diese App, und
    names: deren Kindprozesse nach Namen (comskip, ffmpeg).
    Seit dem letzten Aufruf gemessen; liegt der länger zurück (oder gab es keinen), eine halbe Sekunde lang."""
    with CPU_LOCK:
        a = CPU_LAST.get('sample')
        if not a or time.time() - CPU_LAST['at'] > 30:
            a = cpu_sample()
            time.sleep(0.5)
        b = cpu_sample()
        CPU_LAST.update(sample=b, at=time.time())
    d = b['total'] - a['total']
    if d <= 0:
        return None
    pct = lambda x, y: round(max(0, x - y) / d * 100, 1)  # noqa: E731
    out = {k: min(100.0, pct(b[k], a[k])) for k in ('busy', 'tvh', 'app')}
    # Rechner und Prozesse werden nicht im selben Augenblick gelesen – ein Tick Versatz darf die Teile nicht über
    # das Ganze heben
    out['busy'] = min(100.0, max(out['busy'], round(out['tvh'] + out['app'], 1)))
    out['names'] = {n: pct(t, a['names'].get(n, 0)) for n, t in b['names'].items()}
    return out


TEMP_HWMON = ('coretemp', 'k10temp', 'zenpower', 'cpu_thermal', 'cpu-thermal', 'soc_thermal')
TEMP_ZONES = ('x86_pkg_temp', 'cpu-thermal', 'cpu_thermal', 'soc-thermal', 'soc_thermal', 'cpu')


def cpu_temp(base='/sys/class'):
    """Temperatur des Prozessors in °C oder None: zuerst ein Prozessorsensor (hwmon: coretemp/„Package id 0“,
    k10temp/„Tctl“ …), dann die passende Thermal-Zone, zuletzt irgendeine Zone. Werte außerhalb 1–125 °C zählen
    nicht – manche Boards melden in der ACPI-Zone (acpitz, oft thermal_zone0) dauerhaft 0."""
    def val(path):
        v = read(path).strip()
        t = int(v) / 1000 if v.lstrip('-').isdigit() else None
        return t if t is not None and 1 <= t <= 125 else None
    hw = sorted(glob.glob(base + '/hwmon/hwmon*'))
    for name in TEMP_HWMON:
        for h in hw:
            if read(h + '/name').strip() != name:
                continue
            labels = {f[:-6]: read(f).strip() for f in glob.glob(h + '/temp*_label')}
            best = next((k for k, l in sorted(labels.items()) if l.startswith(('Package', 'Tctl', 'Tdie'))), 'temp1')
            for f in [h + '/' + best + '_input'] + sorted(glob.glob(h + '/temp*_input')):
                t = val(f)
                if t is not None:
                    return t
    zones = [(read(z + '/type').strip(), z) for z in sorted(glob.glob(base + '/thermal/thermal_zone*'))]
    for want in TEMP_ZONES:
        for typ, z in zones:
            if typ == want and val(z + '/temp') is not None:
                return val(z + '/temp')
    for typ, z in zones:
        if not typ.startswith(('iwlwifi', 'acpitz')) and val(z + '/temp') is not None:
            return val(z + '/temp')
    return next((val(z + '/temp') for _t, z in zones if val(z + '/temp') is not None), None)


def system():
    mem = {}
    for line in read('/proc/meminfo').splitlines():
        k, _, v = line.partition(':')
        mem[k] = int(v.split()[0]) * 1024 if v.split() else 0
    return {'temp': cpu_temp(), 'load': os.getloadavg(), 'cpu': cpu_now(), 'cpus': os.cpu_count(),
            'mem_total': mem.get('MemTotal', 0), 'mem_avail': mem.get('MemAvailable', 0),
            'uptime': float((read('/proc/uptime') or '0').split()[0]), 'tool_uptime': time.time() - STARTED,
            'model': model(), 'host': socket.gethostname()}


def status(tvh, recdir):
    subs = [{'title': s.get('title') or '', 'channel': s.get('channel') or '', 'service': s.get('service') or '',
             'state': s.get('state') or '', 'start': s.get('start') or 0, 'errors': s.get('errors') or 0,
             'kbps_in': round((s.get('in') or 0) * 8 / 1000), 'client': s.get('hostname') or s.get('username') or ''}
            for s in tvh.call('status/subscriptions').get('entries', [])]
    recording = [{'title': e.get('disp_title') or '', 'channel': e.get('channelname') or '', 'start': e.get('start'),
                  'stop': e.get('stop'), 'size': e.get('filesize') or 0}
                 for e in running_recordings(tvh)]
    return {'version': tvh.call('serverinfo').get('sw_version'), 'app_version': __version__, 'tuners': tuners(tvh),
            'subscriptions': subs,
            'recording': recording, 'system': system(), 'disk': disk_info(recdir),
            'clients': len(tvh.call('status/connections').get('entries', []))}

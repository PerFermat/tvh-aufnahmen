"""Live-TV: Sender mit laufender und folgenden Sendungen, Stream-Playlists, Senderlogos."""
import json
import re
import time
import urllib.parse

from .i18n import _
from .tvh import icon_url, running_recordings

EPG_HOURS = 8  # so weit voraus werden Sendungen geladen
LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1')


def _brief(e, **extra):
    return dict({'eventId': e.get('eventId'), 'title': e.get('title') or '', 'subtitle': e.get('subtitle') or '',
                 'channelUuid': e.get('channelUuid'), 'start': e.get('start', 0), 'stop': e.get('stop', 0)}, **extra)


def live_channels(tvh, archive=None, upcoming=3):
    now = int(time.time())
    events = {}
    flt = [{'field': 'start', 'type': 'numeric', 'value': now + EPG_HOURS * 3600, 'comparison': 'lt'}]
    for e in tvh.call('epg/events/grid', filter=json.dumps(flt), limit=100000).get('entries', []):
        if e.get('stop', 0) > now and e.get('channelUuid'):
            events.setdefault(e['channelUuid'], []).append(_brief(e))
    # Nach einem harten Neustart fehlen TVHeadend die Programmdaten, bis es sie neu eingelesen hat (bis ~1 h).
    # Sender ganz ohne Daten bekommen solange laufende und folgende Sendungen aus dem eigenen Archiv
    # (alle 10 min abgelegt, bis 3 h voraus) – Abgleich über Startzeit, neueste Angaben zuerst.
    if archive is not None:
        have, seen = set(events), set()
        for e in sorted(archive.day(now - 12 * 3600, now + EPG_HOURS * 3600), key=lambda e: -int(e['eventId'])):
            key = (e.get('channelUuid'), e.get('start'))
            if key[0] and key[0] not in have and key not in seen and e.get('stop', 0) > now:
                seen.add(key)
                events.setdefault(key[0], []).append(_brief(e, archived=True))
    rec = {}  # Sender → Titel der laufenden Aufnahme(n)
    for r in running_recordings(tvh):
        rec.setdefault(r.get('channel'), []).append(r.get('disp_title') or '')
    chans = []
    for c in tvh.call('channel/grid', limit=100000).get('entries', []):
        if not c.get('enabled', True):
            continue
        evs = sorted(events.get(c['uuid'], []), key=lambda e: e['start'])
        current = evs[0] if evs and evs[0]['start'] <= now else None
        chans.append({'uuid': c['uuid'], 'name': c.get('name') or '', 'number': c.get('number') or 0,
                      'tagids': c.get('tags') or [],
                      'icon': icon_url(c),
                      'now': current, 'next': evs[1 if current else 0:][:upcoming], 'rec': rec.get(c['uuid'])})
    chans.sort(key=lambda c: (c['number'] or 1 << 30, c['name'].lower()))
    return {'time': now, 'channels': chans}


def live_event(tvh, archive, timeshift, channel, at):
    """Die Sendung eines Senders zur Uhrzeit at (Aufnahmeknopf im Player; beim Zurückspulen kann sie schon vorbei
    sein – dann aus dem Archiv). rec: wird gerade aufgenommen bzw. schon aus dem Timeshift gesichert."""
    now = time.time()
    at = min(float(at or now), now)
    ev = next((e for e in tvh.call('epg/events/grid', channel=channel, limit=2000).get('entries', [])
               if e.get('channelUuid') == channel and e.get('start', 0) <= at < e.get('stop', 0)), None)
    if not ev:  # laufende nicht aus dem Archiv: nach einem Neustart passt ihre Kennung nicht mehr
        ev = max((e for e in archive.day(at - 12 * 3600, at + 1)
                  if e.get('channelUuid') == channel and at < e.get('stop', 0) <= now),
                 key=lambda e: (e['start'], int(e['eventId'])), default=None)
    if not ev:
        return {}
    if ev['stop'] <= now:
        rec = bool(timeshift.coverage(channel, ev['start'], ev['stop']).get('pending'))
    else:
        rec = any(r.get('channel') == channel and r.get('start', 0) < ev['stop'] and r.get('stop', 0) > ev['start']
                  for r in running_recordings(tvh))
    return dict(_brief(ev), rec=rec, ended=ev['stop'] <= now)


# Qualitätsstufen beim Abspielen: Name in der Oberfläche → Stream-Profil in TVHeadend.
# „Home“ ist das unveränderte Original; die anderen rechnet TVHeadend herunter (Transcode-Profile).
# Name und Beschreibung stehen in den Sprachdateien (quality.<profil>, quality.<profil>.info).
QUALITIES = ['pass', 'WLAN-Intern', 'WLAN-Extern', 'Mobil', 'Mobil-sparsam']


def qualities(tvh):
    """Die Qualitätsstufen, für die es in TVHeadend ein Stream-Profil gibt."""
    have = {p.get('val') for p in tvh.call('profile/list').get('entries', [])}
    return {'qualities': [{'profile': p, 'name': _('quality.' + p), 'info': _('quality.%s.info' % p)}
                          for p in QUALITIES if p in have]}


def channel_playlist(tvh, uuid, client_host, profile=None):
    """M3U von TVHeadend mit Einmal-Ticket statt Passwort. Zeigt der Server auf localhost,
    werden die Adressen auf den Rechner umgeschrieben, über den der Browser zugreift.
    profile wählt die Qualität (Stream-Profil von TVHeadend)."""
    if not re.fullmatch(r'[0-9a-f]{32}', uuid or ''):
        raise ValueError(_('srv.bad_channel'))
    body, _ctype = tvh.get('/playlist/ticket/channel/' + uuid)
    text = body.decode('utf-8', 'replace')
    if profile and profile != 'pass':
        if profile not in {p.get('val') for p in tvh.call('profile/list').get('entries', [])}:
            raise ValueError(_('srv.unknown_quality', q=profile))
        text = re.sub(r'([?&]profile=)[^&\s]*', lambda m: m.group(1) + urllib.parse.quote(profile), text)
    base = urllib.parse.urlsplit(tvh.url)
    client = urllib.parse.urlsplit('//' + (client_host or '')).hostname
    if base.hostname in LOCAL_HOSTS and client and client not in LOCAL_HOSTS:
        netloc = client if base.port is None else '%s:%d' % (client, base.port)
        text = text.replace('%s://%s' % (base.scheme, base.netloc), '%s://%s' % (base.scheme, netloc))
    m = re.search(r'#EXTINF:[^\n]*,([^\n]+)', text)
    return (m.group(1).strip() if m else 'Sender'), text.encode()


def channel_icon(tvh, icon_id):
    if not re.fullmatch(r'\d+', icon_id or ''):
        raise ValueError(_('srv.bad_logo'))
    data, ctype = tvh.get('/imagecache/' + icon_id)
    if not ctype or not ctype.startswith('image/'):
        ctype = ('image/png' if data[:8] == b'\x89PNG\r\n\x1a\n' else
                 'image/jpeg' if data[:3] == b'\xff\xd8\xff' else
                 'image/gif' if data[:4] == b'GIF8' else
                 'image/svg+xml' if b'<svg' in data[:500] else 'application/octet-stream')
    return data, ctype

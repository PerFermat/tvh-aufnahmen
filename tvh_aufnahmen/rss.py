"""RSS-Feeds für Feed-Reader: Treffer der Favoriten und „Jetzt und danach“ je Sender einer Senderliste.

Feed-Reader können sich nicht anmelden – die Feeds sind darum über einen eigenen Schlüssel im Link geschützt
(rss_key, unter Einstellungen neu erzeugbar; ein neuer Schlüssel macht die alten Links ungültig). Die Sendungen
kommen aus dem Zwischenspeicher der Favoriten (alle künftigen Sendungen). Ohne pubDate: Feed-Reader setzen dann den
Zeitpunkt, zu dem sie einen Eintrag zum ersten Mal sehen – neue Treffer erscheinen so oben."""
import hmac
import secrets
import time
from xml.sax.saxutils import escape

from .i18n import _

FAV_MAX = 300       # Einträge im Favoriten-Feed höchstens
COUNTS = (1, 2, 3, 5)  # Sendungen je Sender im Sender-Feed (die laufende zählt mit)


def key(app, new=False):
    """Schlüssel der Feeds – beim ersten Gebrauch (oder auf Wunsch neu) erzeugt."""
    if new or not app.cfg.get('rss_key'):
        app.change(rss_key=secrets.token_urlsafe(18))
    return app.cfg['rss_key']


def key_ok(app, given):
    return bool(app.cfg.get('rss_key')) and hmac.compare_digest(app.cfg['rss_key'], given or '')


def config(app):
    r = app.cfg.get('rss') or {}
    return {'tag': r.get('tag') or '', 'count': r.get('count') if r.get('count') in COUNTS else 2}


def info(app):
    return dict(config(app), key=key(app), counts=COUNTS)


def configure(app, req):
    count = int(req.get('count') or 2)
    if count not in COUNTS:
        raise ValueError('count')
    app.change(rss={'tag': str(req.get('tag') or ''), 'count': count})
    return info(app)


def when(ts):
    """„Mo 21.12. 20:15“ in der Oberflächensprache (Wochentage aus der Sprachdatei)."""
    t = time.localtime(ts)
    return '%s %s' % (_('rss.wd%d' % t.tm_wday), time.strftime('%d.%m. %H:%M', t))


def item(title, text, link, guid):
    return ('<item><title>%s</title><description>%s</description><link>%s</link>'
            '<guid isPermaLink="false">%s</guid></item>') % (escape(title), escape(text or ''), escape(link),
                                                             escape(guid))


def channel_xml(title, link, items):
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel><title>%s</title><link>%s</link>'
           '<description>%s</description><ttl>30</ttl>%s</channel></rss>\n') % (
               escape(title), escape(link), escape(title), ''.join(items))
    return xml.encode()


def ev_text(e):
    sub = (e.get('subtitle') or '').split('\n')[0]
    desc = e.get('description') or ''
    return '\n'.join(x for x in (sub if sub != e.get('title') else '', desc[:600]) if x)


def favorites_feed(app, base, cat=None):
    """Alle künftigen Treffer der Favoriten (bzw. einer Kategorie), nach Beginn; je Sendung einmal, mit den
    Stichwörtern, die sie treffen."""
    fav = app.favorites
    d = fav.data
    if cat:  # Kennung oder Name der Kategorie
        hit = next((c for c in d['cats'] if c['id'] == cat or (c.get('name') or '').lower() == cat.lower()), None)
        if not hit:
            raise ValueError(_('srv.fav_not_found'))
        cat = hit['id']
    items = [i for i in d['items'] if not cat or i.get('cat') == cat]
    found = {}
    for it in items:
        for e in fav.matches(it):
            found.setdefault(e['eventId'], (e, []))[1].append(it['term'])
    out = []
    for e, terms in sorted(found.values(), key=lambda x: x[0]['start'])[:FAV_MAX]:
        title = '%s · %s · %s' % (when(e['start']), e.get('channelName') or '', e.get('title') or '')
        text = '★ %s\n%s' % (', '.join(terms), ev_text(e))
        out.append(item(title, text, base + '/#fav', '%s@%d' % (e.get('channelUuid'), e['start'])))
    name = next((c['name'] for c in d['cats'] if c['id'] == cat), '') if cat else ''
    return channel_xml(_('rss.fav_title') + (' – ' + name if name else ''), base + '/#fav', out)


def find_tag(app, value):
    """Senderliste (Kanal-Tag) über Kennung oder Namen → Kennung."""
    tags = app.tvh.call('channeltag/grid', limit=1000, all=1).get('entries', [])
    hit = next((t for t in tags if t['uuid'] == value or (t.get('name') or '').lower() == value.lower()), None)
    if not hit:
        raise ValueError(_('rss.no_list', name=value))
    return hit['uuid']


def channels_feed(app, base, now=None, tag=None):
    """Je Sender der Senderliste (im Link angegeben, sonst eingestellt, ohne: alle) die laufende und die nächsten
    Sendungen."""
    now = now or time.time()
    cfg = config(app)
    tag = find_tag(app, tag) if tag else cfg['tag']
    events, chans = app.favorites.epg()
    chans = [c for c in chans if c.get('enabled', True) and (not tag or tag in (c.get('tags') or []))]
    chans.sort(key=lambda c: (c.get('number') or 1 << 30, (c.get('name') or '').lower()))
    by = {}
    for e in events:
        if e.get('stop', 0) > now:
            by.setdefault(e.get('channelUuid'), []).append(e)
    out = []
    for c in chans:
        for i, e in enumerate(sorted(by.get(c['uuid'], []), key=lambda e: e['start'])[:cfg['count']]):
            mark = _('rss.now') if e['start'] <= now else time.strftime('%H:%M', time.localtime(e['start']))
            title = '%s · %s %s' % (c.get('name') or '', mark, e.get('title') or '')
            text = '%s–%s\n%s' % (time.strftime('%H:%M', time.localtime(e['start'])),
                                  time.strftime('%H:%M', time.localtime(e['stop'])), ev_text(e))
            out.append(item(title, text, base + '/#live', '%s@%d' % (c['uuid'], e['start'])))
    return channel_xml(_('rss.ch_title'), base + '/#live', out)

"""R-IV.1614(c)3 -- build 27: other markets on the desktop (under the overnight line) and on the
phone's Market screen (under the overnight lines), at 1280 and 375 px.

Run:  python tests/test_r1614_b27_world_lines.py

EVERY FIXTURE IS INVENTED (the repo is public). The served answer is the backend's own
`world_indexes.payload()` over made-up rows, the route's error answer, or a 500. Clock SET.
"""
import json
import os
import sys
import threading
import http.server
import socketserver
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
sys.path.insert(0, os.path.join(REPO, 'backend'))
from stable_engine import world_indexes as wi  # noqa: E402

UTC = timezone.utc
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:500] if x and not c else ''))
    if not c:
        fails.append(n)


def at(tz, y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(tz)).astimezone(UTC)


NOW = at('Asia/Tokyo', 2026, 12, 10, 10, 20)      # Wed 20:20 ET: Tokyo open, Europe shut


def row(sym, last, prev, prev_date, bar_ts, late=None):
    return {'symbol': sym, 'label': wi.INDEXES[sym]['label'], 'last': last, 'prev_close': prev,
            'prev_date': prev_date, 'pct': round((last / prev - 1) * 100, 3), 'bar_ts': bar_ts,
            'session_date': bar_ts.astimezone(wi.zone(sym)).date(), 'lateness_s': late, 'status': 'open',
            'reason': None, 'fetched_at': bar_ts}


ROWS = [row('^N225', 50250.0, 50000.0, date(2026, 12, 9), at('Asia/Tokyo', 2026, 12, 10, 10, 0), late=900),
        row('^HSI', 25100.0, 25000.0, date(2026, 12, 8), at('Asia/Hong_Kong', 2026, 12, 9, 15, 55)),
        row('^GDAXI', 24000.0, 24100.0, date(2026, 12, 8), at('Europe/Berlin', 2026, 12, 9, 17, 25)),
        row('^FTSE', 9800.0, 9750.0, date(2026, 12, 8), at('Europe/London', 2026, 12, 9, 16, 25))]
GOOD = json.loads(json.dumps(wi.payload(NOW, rows=ROWS, sharp={}), default=str))
ERR = {'as_of': NOW.isoformat(), 'display_only': True, 'alerts_on': False, 'lines': [],
       'error': 'the stored reads could not be read'}
STATE = {}


def route(r):
    u = r.request.url

    def j(o, code=200):
        r.fulfill(status=code, content_type='application/json', body=json.dumps(o, default=str))
    s = 'closed'
    if '/api/stable/world-indexes' in u:
        return j({'detail': 'boom'}, 500) if STATE['wl'] == 500 else j(STATE['wl'])
    if '/api/stable/overnight-line' in u:
        return j({'session': s, 'drawn': True, 'lines': [], 'closed_text': 'Closed · overnight opens 9:00 PM ET'})
    if '/api/stable/index-strip' in u:
        vals = {'SPY': -0.4, 'QQQ': -0.5, 'IWM': 0.3, 'DIA': 0.1, 'RSP': 0.2, 'SMH': -1.0}
        return j({'indices': [{'symbol': k, 'kind': 'index', 'value': v, 'as_of': '2026-12-09T21:00:00Z'} for k, v in vals.items()],
                  'incoherent': [], 'as_of': '2026-12-09T21:00:00Z', 'data_age_seconds': 600, 'degraded': False,
                  'flatline': False, 'market_session': s, 'session': 'closed'})
    if '/api/stable/futures' in u:
        return j({'futures': [], 'etfs': [], 'market_session': s, 'session': 'closed'})
    if '/api/layout' in u:
        return j({'layout': [], 'updated_at': None})
    return j({}, 404)


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

DESK = """() => { const e = document.getElementById('worldLine'); const o = document.getElementById('overnightLine');
  if (!e) return null; return { hidden: e.hidden, after: !!(o && o.nextElementSibling === e),
  cells: [...e.querySelectorAll('.wl-cell')].map(c => ({ t: c.textContent, s: c.dataset.wl })) }; }"""
PHONE = """() => { const ol = [...document.querySelectorAll('#pv2 .pv2-ol')]; const wl = [...document.querySelectorAll('#pv2 .pv2-wl')];
  return { wl: wl.map(c => ({ t: c.textContent, s: c.dataset.pv2Wl, home: !!c.closest('[data-pv2-home="market"]') })),
  under: ol.length > 0 && wl.length > 0 && !!(ol[ol.length - 1].compareDocumentPosition(wl[0]) & Node.DOCUMENT_POSITION_FOLLOWING) }; }"""

WANT = ['Nikkei 225 · 50,250.00 · +0.5% vs Wed close · 8:05 PM ET · ~15 min late',
        'Hang Seng · closed · 25,100.00 · +0.4% vs Tue close · opens 8:30 PM ET',
        'DAX · closed · 24,000.00 · −0.4% vs Tue close · opens Thu 3:00 AM ET',
        'FTSE 100 · closed · 9,800.00 · +0.5% vs Tue close · opens Thu 3:00 AM ET',
        'Euro Stoxx 50 · NO READING']

with sync_playwright() as p:
    b = p.chromium.launch()
    for w, h in ((1280, 900), (375, 812)):
        for label, answer in (('lines', GOOD), ('route error', ERR), ('route 500', 500)):
            STATE.clear()
            STATE['wl'] = answer
            ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
            ctx.clock.set_fixed_time(NOW)
            ctx.route('**/api/**', route)
            ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
            pg = ctx.new_page()
            errs = []
            pg.on('pageerror', lambda e: errs.append(str(e)))
            pg.goto(BASE + 'v2.html' + ('?phone=old' if w < 769 else '?wide=old'), wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
            pg.wait_for_timeout(3000)
            tag = '%d %s' % (w, label)
            want = WANT if answer is GOOD else (
                ['Other markets: NO READING · the stored reads could not be read'] if answer is ERR
                else ['Other markets: NO READING · the hub answered 500'])
            if w > 500:
                d = pg.evaluate(DESK)
                check(tag + ': the lines sit under the overnight line', d and d['after'] and not d['hidden'], d)
                check(tag + ': the lines as served', d and [c['t'] for c in d['cells']] == want, d and [c['t'] for c in d['cells']])
            else:
                c = pg.evaluate(PHONE)
                card = [x['t'] for x in c['wl'] if not x['home']]
                check(tag + ': the Market screen carries the lines, under the overnight lines',
                      card == want and c['under'], c)
                check(tag + ': Home does not', not any(x['home'] for x in c['wl']), c)
                sw = pg.evaluate("() => document.documentElement.scrollWidth")
                check(tag + ': nothing runs off the 375 px screen', sw <= 375, sw)
            check(tag + ': no page error', not errs, errs)
            ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

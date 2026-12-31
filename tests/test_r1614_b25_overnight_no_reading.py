"""R-IV.1614(c)1 -- build 25: the overnight line says NO READING when its route fails. (Its second half,
the ETF sub-lines of the desktop's futures cells, went with the futures: R-IV.1690.)

Run:  python tests/test_r1614_b25_overnight_no_reading.py

EVERY FIXTURE IS INVENTED (the repo is public). The overnight answer is the backend's own
`overnight_line.payload()` over made-up rows, or the route's own error answer, or a 500.
The browser clock is SET, never waited for.

1. The route's error answer (200 with `error`, no lines) in the overnight session: one line,
   "Overnight line: NO READING · the stored reads could not be read", desktop and phone (card + Home).
2. The route failing outright (500) in the overnight session: the same line with "the hub answered 500".
3. The route failing in the REGULAR session: no line on either page (in session there is none).
4. Desktop funds' cells (R-IV.1690), overnight session: one cell a fund, its own percent and the time of
   its own price; no second reading under it. A fund that could not be read says UNAVAILABLE.
"""
import json
import os
import re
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
from stable_engine import overnight_line as ol  # noqa: E402

ET = ZoneInfo('America/New_York')
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:500] if x and not c else ''))
    if not c:
        fails.append(n)


def at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET).astimezone(timezone.utc)


def rows_at(now, base_day):
    """SPY fresh (last trade 1 min ago), QQQ a failed read, IWM 22 minutes old."""
    def r(sym, last, base, age_min=1, reason=None):
        return {'symbol': sym, 'read_at': now, 'last': last, 'base': base,
                'pct': None if last is None else round((last / base - 1) * 100, 4),
                'base_date': base_day, 'last_trade_at': now - timedelta(minutes=age_min), 'reason': reason}
    return [r('SPY', 100.0, 100.4), r('QQQ', None, 200.0, reason='the vendor sent no reading'),
            r('IWM', 50.5, 50.0, age_min=22)]


NIGHT = at(2026, 12, 10, 2, 14)          # Thu 02:14 ET: the overnight session
AFTER = at(2026, 12, 9, 17, 0)           # Wed 17:00 ET: after hours
REG = at(2026, 12, 10, 10, 0)            # Thu 10:00 ET: regular
ROUTE_ERROR = {'session': 'overnight', 'as_of': NIGHT.isoformat(), 'display_only': True, 'drawn': True,
               'lines': [], 'closed_text': None, 'next_session': None,
               'error': 'the stored reads could not be read'}

FUNDS = [('SPY', 'S&P 500', -0.4, '2026-12-10T07:08:00Z'), ('QQQ', 'Nasdaq 100', None, None),
         ('IWM', 'Russell 2000', 1.0, '2026-12-10T06:47:00Z'), ('SLV', 'Silver', 0.1, '2026-12-10T00:55:00Z')]


def funds(session):
    return {'market_session': session, 'session': 'open', 'data_delay_minutes': 0, 'data_age_seconds': 300,
            'degraded': False, 'flatline': False, 'base_session_expected': '2026-12-09', 'stale_base': [], 'etfs': [],
            'futures': [{'symbol': s, 'kind': 'fund', 'label': lab, 'pct': pct, 'last': None if pct is None else 1000.0,
                         'base': 997.5, 'base_session': '2026-12-09', 'bar_ts': bar, 'spark': [1, 2, 3],
                         'reason': 'the vendor returned no bars' if pct is None else None} for s, lab, pct, bar in FUNDS]}


STATE = {}


def route(r):
    u = r.request.url

    def j(o, code=200):
        r.fulfill(status=code, content_type='application/json', body=json.dumps(o, default=str))
    s = STATE['session']
    if '/api/stable/overnight-line' in u:
        if STATE['ol'] == 500:
            return j({'detail': 'boom'}, 500)
        return j(STATE['ol'])
    if '/api/stable/index-strip' in u:
        vals = {'SPY': -0.4, 'QQQ': -0.5, 'IWM': 0.3, 'DIA': 0.1, 'RSP': 0.2, 'SMH': -1.0}
        return j({'indices': [{'symbol': k, 'kind': 'index', 'value': v, 'as_of': '2026-12-09T21:00:00Z'} for k, v in vals.items()],
                  'incoherent': [], 'as_of': '2026-12-09T21:00:00Z', 'data_age_seconds': 600, 'degraded': False,
                  'flatline': False, 'market_session': s, 'session': 'open' if s == 'regular' else 'closed'})
    if '/api/stable/futures' in u:
        return j(funds(s) if STATE.get('fut') else {'futures': [], 'etfs': [], 'market_session': s, 'session': 'closed'})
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

DESK = """() => { const e = document.getElementById('overnightLine'); if (!e) return null;
  return { hidden: e.hidden, cells: [...e.querySelectorAll('.ol-cell')].map(c => ({ t: c.textContent, s: c.dataset.ol, why: c.title || '' })) }; }"""
PHONE = """() => [...document.querySelectorAll('#pv2 .pv2-ol')].map(c => ({ t: c.textContent, s: c.dataset.pv2Ol,
  home: !!c.closest('[data-pv2-home="market"]'), why: c.title || '' }))"""
SUBS = """() => [...document.querySelectorAll('#indexStrip .fut-cell')].map(c => ({
  sym: c.querySelector('.sym').textContent, sub: c.querySelector('.ext').textContent, title: c.title }))"""

with sync_playwright() as p:
    b = p.chromium.launch()

    def page(w, h, now, session, ol_answer, fut=False):
        STATE.clear()
        STATE.update(session=session, ol=ol_answer, fut=fut)
        ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
        ctx.clock.set_fixed_time(now)
        ctx.route('**/api/**', route)
        ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
        pg = ctx.new_page()
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto(BASE + 'v2.html' + ('?phone=old' if w < 769 else '?wide=old'), wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
        pg.wait_for_timeout(3000)
        return ctx, pg, errs

    # 1-3: the line, desktop and phone
    for w, h in ((1280, 900), (375, 812)):
        for label, now, session, answer, want in (
                ('route error answer', NIGHT, 'overnight', ROUTE_ERROR,
                 'Overnight line: NO READING · the stored reads could not be read'),
                ('route 500', NIGHT, 'overnight', 500, 'Overnight line: NO READING · the hub answered 500'),
                ('route 500 in session', REG, 'regular', 500, None)):
            ctx, pg, errs = page(w, h, now, session, answer)
            tag = '%d %s' % (w, label)
            if w > 500:
                d = pg.evaluate(DESK)
                if want is None:
                    check(tag + ': no line in the regular session', d and d['hidden'], d)
                else:
                    check(tag + ': one NO READING line with the reason',
                          d and not d['hidden'] and [c['t'] for c in d['cells']] == [want]
                          and d['cells'][0]['s'] == 'no_reading', d)
            else:
                c = pg.evaluate(PHONE)
                if want is None:
                    check(tag + ': no line on the phone in the regular session', c == [], c)
                else:
                    card = [x['t'] for x in c if not x['home']]
                    home = [x['t'] for x in c if x['home']]
                    check(tag + ': the INDEXES card and Home both say NO READING with the reason',
                          card == [want] and home == [want], c)
                    sw = pg.evaluate("() => document.documentElement.scrollWidth")
                    check(tag + ': nothing runs off the 375 px screen', sw <= 375, sw)
            check(tag + ': no page error', not errs, errs)
            ctx.close()

    # 4: the funds' cells in the overnight session
    ctx, pg, errs = page(1280, 900, NIGHT, 'overnight', ol.payload(NIGHT, rows=rows_at(NIGHT, date(2026, 12, 9))), fut=True)
    s = {x['sym']: x for x in pg.evaluate(SUBS)}
    check('overnight: one cell a fund', list(s) == ['SPY', 'QQQ', 'IWM', 'SLV'], s)
    check('overnight: each says what it stands for and when its own price is from',
          [s.get(k, {}).get('sub') for k in ('SPY', 'IWM', 'SLV')] == ['S&P 500 · 2:08 AM', 'Russell 2000 · 1:47 AM', 'Silver · 7:55 PM'], s)
    check('overnight: a fund that could not be read says so and why',
          s.get('QQQ', {}).get('sub') == 'Nasdaq 100'
          and pg.evaluate("() => { const c = [...document.querySelectorAll('#indexStrip .fut-cell .ix-unavail')]; return c.map(x => [x.textContent, x.title]); }")
          == [['UNAVAILABLE', 'the vendor returned no bars']], s)
    check('overnight funds: no page error', not errs, errs)
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

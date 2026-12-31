"""R-IV.1611(e) -- build 20: Movers is not a fault because the market shut; Sectors name the close's
date; the funds' small line says when its price is from.

Run:  python tests/test_r1611_b20_movers_sectors.py

EVERY FIXTURE IS INVENTED (the repo is public). The browser clock is SET, never waited for.
Widths: 1280 and 375.
"""
import json
import os
import re
import sys
import threading
import http.server
import socketserver
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:400] if x and not c else ''))
    if not c:
        fails.append(n)


NIGHT = datetime(2026, 12, 10, 7, 14, tzinfo=timezone.utc)     # Thu 02:14 ET, overnight
SAT = datetime(2026, 12, 12, 17, 0, tzinfo=timezone.utc)       # Sat 12:00 ET
CLOSED_FIELDS = {
    'night': {'market_session': 'overnight', 'session': 'closed', 'last_close_date': '2026-12-09',
              'next_regular_open': '2026-12-10T09:30:00-05:00'},
    'sat': {'market_session': 'closed', 'session': 'closed', 'last_close_date': '2026-12-11',
            'next_regular_open': '2026-12-14T09:30:00-05:00'},
}
STATE = {}


def route(r):
    u = r.request.url
    f = CLOSED_FIELDS[STATE['when']]

    def j(o, code=200):
        r.fulfill(status=code, content_type='application/json', body=json.dumps(o))
    if '/api/stable/movers' in u:
        # A list 9 hours old: the SERVER's age rule (build 20) no longer flags it, but this fixture
        # sends degraded=true anyway, as an old server would: the page must still say closed.
        return j(dict(f, gainers=[{'ticker': 'AAA', 'pct': 9.1, 'theme': None}], losers=[{'ticker': 'BBB', 'pct': -7.2, 'theme': None}],
                      as_of='2026-12-09T22:00:00Z', data_age_seconds=33000, degraded=True, flatline=False,
                      change_date='2026-12-09', change_words='on Wed 12/9'))
    if '/api/stable/sector-divergence' in u:
        if STATE['when'] == 'sat':
            return j(dict(f, sectors=None, degraded=True, as_of=None, data_age_seconds=None, flatline=False))
        return j(dict(f, window='1d', degraded=False, flatline=False, as_of='2026-12-09T21:00:00Z', data_age_seconds=36000,
                      sectors=[{'symbol': s, 'series': [{'ts': '2026-12-09T21:00:00Z', 'value': v}]}
                               for s, v in (('XLK', 0.9), ('XLE', -0.6), ('XLF', 0.1))]))
    if '/api/stable/index-strip' in u:
        vals = {'SPY': 0.2, 'QQQ': 0.3, 'IWM': -0.1, 'DIA': 0.1, 'RSP': 0.0, 'SMH': 0.5}
        return j(dict(f, indices=[{'symbol': k, 'kind': 'index', 'value': v, 'as_of': '2026-12-09T21:00:00Z'} for k, v in vals.items()],
                      incoherent=[], as_of='2026-12-09T21:00:00Z', data_age_seconds=36000, degraded=False, flatline=False))
    if '/api/stable/futures' in u:
        if STATE.get('nofut'):
            return j({'futures': [], 'etfs': [], 'market_session': f['market_session'], 'session': 'closed'})
        return j({'futures': [{'symbol': 'SPY', 'kind': 'fund', 'label': 'S&P 500', 'last': 100.0, 'base': 99.5, 'pct': 0.5,
                               'bar_ts': '2026-12-10T07:05:00Z', 'base_session': '2026-12-09', 'spark': []},
                              {'symbol': 'UNG', 'kind': 'fund', 'label': 'Natural gas', 'last': 10.03, 'base': 10.0, 'pct': 0.3,
                               'bar_ts': '2026-12-10T00:55:00Z', 'base_session': '2026-12-09', 'spark': []}],
                  'etfs': [], 'base_session_expected': '2026-12-09', 'data_delay_minutes': 0, 'as_of': '2026-12-10T07:10:00Z',
                  'data_age_seconds': 240, 'degraded': False, 'flatline': False,
                  'market_session': f['market_session'], 'session': 'open'})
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


def load(b, w, h, at, **state):
    STATE.clear()
    STATE.update(state)
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
    ctx.clock.set_fixed_time(at)
    ctx.route('**/api/**', route)
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + 'v2.html' + ('?phone=old' if w < 769 else '?wide=old'), wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
    pg.wait_for_timeout(3000)
    return ctx, pg, errs


T = "(id) => { const e = document.getElementById(id); return e ? e.textContent : null; }"
C = "(id) => { const e = document.getElementById(id); return e ? e.className : null; }"

with sync_playwright() as p:
    b = p.chromium.launch()

    ctx, pg, errs = load(b, 1280, 900, NIGHT, when='night')
    check('1280 night: the Movers dot is closed (grey), not down (red)',
          'closed' in (pg.evaluate(C, 'moversHealthDot') or '') and 'down' not in pg.evaluate(C, 'moversHealthDot'),
          pg.evaluate(C, 'moversHealthDot'))
    age = pg.evaluate(T, 'moversAge') or ''
    check('1280 night: Movers says regular session closed and whose change it is',
          age.startswith('regular session closed · change on Wed 12/9 · '), age)
    check('1280 night: the page\'s overall dot is not red because the market shut',
          'down' not in (pg.evaluate(C, 'dataHealthDot') or ''), pg.evaluate(C, 'dataHealthDot'))
    check('1280 night: the Sectors title names the close, not today',
          pg.evaluate(T, 'divTitle') == 'Sectors vs SPY · Wed 12/9 close', pg.evaluate(T, 'divTitle'))
    leg = pg.evaluate("() => (document.querySelector('.sv-leg') || {}).textContent || ''")
    check('1280 night: the Sectors legend reads "bar = Wed 12/9 close vs SPY"', leg.startswith('bar = Wed 12/9 close vs SPY'), leg)
    sub = pg.evaluate("() => [...document.querySelectorAll('.fut-cell .ext')].map(e => e.textContent)")
    check('1280 night: each fund says when its price is from', sub == ['S&P 500 · 2:05 AM', 'Natural gas · 7:55 PM'], sub)
    head = [pg.evaluate(T, 'indexTitle'), pg.evaluate(T, 'indexSub')]
    check('1280 night: the bar is called Funds and says what it is measured from, with no delay',
          head[0].startswith('Funds') and 'since' in head[1] and 'delayed' not in head[1], head)
    tip = pg.evaluate("() => (document.querySelector('.fut-cell') || {}).title || ''")
    check('1280 night: the tooltip times its price in ET', 'last price 2:05 AM ET' in tip and tip.startswith('SPY, S&P 500'), tip)
    check('1280 night: no page error', not errs, errs)
    ctx.close()

    ctx, pg, errs = load(b, 1280, 900, NIGHT, when='night', nofut=True)
    check('1280 night, no rows: the frozen strip says so in its header',
          pg.evaluate(T, 'indexSub') == 'regular session closed · Wed 12/9 close', pg.evaluate(T, 'indexSub'))
    ctx.close()

    ctx, pg, errs = load(b, 375, 812, NIGHT, when='night')
    txt = pg.evaluate("() => (document.getElementById('pv2') || document.body).textContent")
    check('375 night: the Sectors card names the close', 'beating SPY · Wed 12/9 close' in txt, re.findall(r'beating SPY[^A-Z]{0,30}', txt))
    check('375 night: Sectors never says "today" at night', 'beating SPY today' not in txt)
    check('375 night: Movers names whose change', 'the biggest gainer on Wed 12/9' in txt, re.findall(r'biggest [a-z]+[^.]{0,20}', txt))
    check('375 night: no page error', not errs, errs)
    ctx.close()

    ctx, pg, errs = load(b, 375, 812, SAT, when='sat')
    txt = pg.evaluate("() => (document.getElementById('pv2') || document.body).textContent")
    check('375 Saturday: the weekend line carries the date the sectors read again',
          'the sectors read again at 9:30 ET Mon 12/14.' in txt, re.findall(r'read again[^.]{0,30}', txt))
    check('375 Saturday: no page error', not errs, errs)
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

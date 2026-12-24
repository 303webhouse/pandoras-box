"""R-IV.1566(e)3 and R-IV.1580(g) -- piece 3: the Backdrop screen, wired; state words in the plain face.

Rules (each has a check):
  - the 10-year headline is the live tick or FRED's close BY THE DESKTOP'S OWN RULE
    (window.__v2.ycLiveHead, R-IV.1363(c)), never a copy: in session with a verified tick it is
    the tick, with FRED's close and date beside it; market closed, it is FRED's close; the 2Y
    never takes a live headline;
  - the curve card shows the shape word and both spreads; USD CARRY shows DXY and AUD/JPY;
  - a failed, degraded or stale read is NO DATA with the reason, never an old value;
  - the River link opens the classic page for this visit only (?phone=peek, never remembered)
    at the River tile, and is at least 44px tall;
  - NO DATA and NO READING are set in the plain face, never the logo lettering ('Orbit');
  - no text under 12px.

Run:  python tests/test_r1566_phone_backdrop.py
The payloads are made-up shapes of the two routes.
"""
import json
import os
import sys
import threading
import http.server
import socketserver
from datetime import datetime, timedelta, timezone

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:300] if x and not c else ''))
    if not c:
        fails.append(n)


NOW = datetime.now(timezone.utc)
TICK_AT = (NOW - timedelta(minutes=12)).isoformat()


def tenor(name, lvl, chg=1.0, ago=None, as_of='2026-12-02', reason=None):
    return {'tenor': name, 'series': 'X', 'level_pct': lvl, 'month_ago_pct': ago, 'as_of': as_of,
            'change_bp': chg, 'label': None, 'pulse': False, 'tooltip': '', 'unavailable_reason': reason}


def tick(name, last, chg, verified=True):
    return {'tenor': name, 'verified': verified, 'last_pct': last if verified else None,
            'change_bp': chg if verified else None, 'as_of': TICK_AT, 'reason': None if verified else 'no symbol'}


def yc(ten10=5.08, ticks=True, error=None):
    if error:
        return {'error': error}
    return {
        'as_of': '2026-12-02', 'as_of_spreads': '2026-12-03',
        'tenors': [tenor('3M', 4.33, 1.0, 4.16), tenor('2Y', 4.86, 2.0, 4.70), tenor('5Y', 4.91, 2.0, 4.80),
                   tenor('10Y', ten10, 1.0, 4.95, reason=None if ten10 is not None else 'DGS10 returned no usable observation'),
                   tenor('30Y', 5.42, 1.0, 5.30)],
        'spreads': {'2s10s': {'bp': 22.0, 'change_bp': 1.0, 'label': None, 'spark': [41, 40, 33, 27, 22],
                              'un_inverted': None, 'inverted': False},
                    '3m10s': {'bp': 74.0, 'change_bp': 0.0, 'label': None, 'spark': [86, 88, 80, 74],
                              'un_inverted': None, 'inverted': False}},
        'shape': {'word': 'FLAT', 'basis': '2s10s 22bp, under the 25bp flat threshold'},
        'intraday': {'tenors': ({'3M': tick('3M', 4.213, 1.1), '2Y': tick('2Y', None, None, verified=False),
                                 '5Y': tick('5Y', 4.842, -1.8), '10Y': tick('10Y', 5.006, -7.0),
                                 '30Y': tick('30Y', 5.361, -6.0)} if ticks else {})},
    }


def fx(session='regular', age=30, degraded=False, flat=False):
    return {'fx': [{'symbol': 'DXY', 'day_change_pct': -0.186, 'level': 104.861, 'as_of': NOW.isoformat(),
                    'series': [{'ts': NOW.isoformat(), 'value': v} for v in (105.0, 104.9, 104.85)]},
                   {'symbol': 'AUDJPY', 'day_change_pct': -0.783, 'level': 105.716, 'as_of': NOW.isoformat(),
                    'series': []}],
            'as_of': (NOW - timedelta(seconds=age)).isoformat(), 'data_age_seconds': age, 'degraded': degraded,
            'flatline': flat, 'market_session': session, 'session': 'open' if session == 'regular' else 'closed'}


STATE = {}


def route(r):
    u = r.request.url
    for key, path in (('yc', '/api/yield-curve'), ('fx', '/api/stable/fx'), ('tide', '/api/board/tide')):
        if path in u:
            body = STATE.get(key)
            if body is None:
                return r.fulfill(status=500, content_type='application/json', body='{}')
            return r.fulfill(status=200, content_type='application/json', body=json.dumps(body))
    if '/api/layout' in u:
        return r.fulfill(status=200, content_type='application/json', body=json.dumps({'layout': [], 'updated_at': None}))
    return r.fulfill(status=404, content_type='application/json', body='{}')


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

CARDS = """() => Array.from(document.querySelectorAll('#pv2 .pv2-screen[data-pv2-n="7"] .pv2-card'))
  .map(c => c.innerText)"""
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""
STATE_FONTS = """() => Array.from(document.querySelectorAll('#pv2 .pv2-word'))
  .filter(e => /^NO\\b/.test(e.textContent.trim()))
  .map(e => [e.textContent.trim(), getComputedStyle(e).fontFamily])"""


def load(b, **state):
    STATE.clear()
    STATE.update(state)
    ctx = b.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    ctx.route('**/api/**', route)
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + 'v2.html?phone=old', wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
    pg.wait_for_timeout(2500)
    return ctx, pg, errs


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. In session with verified ticks: the 10-year headline is the live tick, by the desktop's rule.
    ctx, pg, errs = load(b, yc=yc(), fx=fx())
    cards = pg.evaluate(CARDS)
    check('four Backdrop cards', len(cards) == 4, cards)
    yc_, cv, fxc, rv = (cards + ['', '', '', ''])[:4]
    rule = pg.evaluate("""() => [window.__v2.ycLiveHead('10Y', {verified: true, last_pct: 5.0}, false),
                                 window.__v2.ycLiveHead('10Y', {verified: true, last_pct: 5.0}, true),
                                 window.__v2.ycLiveHead('2Y', {verified: true, last_pct: 4.8}, false),
                                 window.__v2.ycLiveHead('10Y', {verified: false, last_pct: 5.0}, false)]""")
    check('the desktop rule: live in session, FRED when closed, never for 2Y, never unverified',
          rule == [True, False, False, False], rule)
    check('in session the 10-year headline is the live tick, with FRED\'s close and date beside it',
          '5.01%' in yc_ and 'Live 10-year tick' in yc_ and '5.08%' in yc_ and 'live ' in yc_ and ' ET' in yc_, yc_)
    check('the 10-year change is the tick\'s, in bp', '−7.0bp' in yc_, yc_)
    check('the live change names its base: since the open of the day, as the desktop intra figure',
          "since today's open" in yc_, yc_)
    check('the 2Y chip is FRED\'s close (no live headline for 2Y); 3M is FRED too (desktop rule)',
          '2Y 4.86%' in yc_ and '3M 4.33%' in yc_ and '30Y 5.36%' in yc_, yc_)
    check('the curve card: shape word, both spreads, FRED date', 'FLAT' in cv and '2s10s +22bp' in cv
          and '3m10s +74bp' in cv and "FRED's 2s10s series, as of" in cv, cv)  # R-IV.1601(c)6
    check('USD carry: DXY level and change, AUD/JPY', '104.86' in fxc and '−0.19%' in fxc and 'AUDJPY 105.72' in fxc, fxc)
    link = pg.evaluate("""() => { const a = document.querySelector('#pv2 .pv2-screen[data-pv2-n="7"] .pv2-link');
      return a && [a.getAttribute('href'), a.getBoundingClientRect().height]; }""")
    check('the River link opens the classic page for this visit, at the River tile, 44px tall',
          link and link[0] == '/app?phone=peek#riverTile' and link[1] >= 44, link)
    check('the River tile carries the anchor', pg.evaluate("() => !!document.getElementById('riverTile')"))
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('in session: no page errors', not errs, errs)
    ctx.close()

    # 2. Market closed: the headline is FRED's settled close, whatever the tick says.
    ctx, pg, errs = load(b, yc=yc(), fx=fx(session='after_hours', age=4000))
    y0 = pg.evaluate(CARDS)[0]
    check('closed: the 10-year headline is FRED\'s close with its date, not the tick',
          '5.08%' in y0 and 'FRED close of' in y0 and 'Regular session closed' in y0 and 'market closed' not in y0 and 'Live 10-year' not in y0, y0)  # R-IV.1602(c)
    ctx.close()

    # 3. No verified ticks in session: FRED's close, said as such.
    ctx, pg, errs = load(b, yc=yc(ticks=False), fx=fx())
    y0 = pg.evaluate(CARDS)[0]
    check('no tick in session: FRED\'s close, and it says there is no live tick',
          '5.08%' in y0 and 'no live tick' in y0, y0)
    ctx.close()

    # 4. Failures: NO DATA with the reason, never an old value; state words in the plain face.
    ctx, pg, errs = load(b, yc=yc(ten10=None), fx=fx(degraded=True))
    cards = pg.evaluate(CARDS)
    check('10Y unavailable: YIELDS says NO DATA with the series\' own reason',
          'NO DATA' in cards[0] and 'DGS10' in cards[0] and '%' not in cards[0], cards[0])
    check('FX degraded: USD CARRY says NO DATA, no figure', 'NO DATA' in cards[2] and '104.86' not in cards[2], cards[2])
    ctx.close()
    ctx, pg, errs = load(b, fx=fx(age=2000))
    cards = pg.evaluate(CARDS)
    check('every yield read failing: YIELDS and THE CURVE say NO DATA', 'NO DATA' in cards[0] and 'NO DATA' in cards[1], cards[:2])
    check('FX 33 min old in session (R-IV.1583(e)): the dollar index stays, with "33 min old" and why',
          'NO DATA' not in cards[2] and '104.86' in cards[2] and '33 min old' in cards[2] and 'late during the session' in cards[2], cards[2])
    fonts = pg.evaluate(STATE_FONTS)
    check('R-IV.1580(g): every NO DATA word is in the plain face, never the logo lettering',
          fonts and all('Orbit' not in f for _, f in fonts), fonts)
    check('failures: no page errors', not errs, errs)
    ctx.close()

    # 5. The tide's NO READING (after hours, no reading) is in the plain face too.
    tide = {'tide': None, 'as_of': None, 'data_age_seconds': None, 'degraded': True,
            'market_session': 'after_hours', 'session': 'after_hours'}
    ctx, pg, errs = load(b, yc=yc(), fx=fx(), tide=tide)
    fonts = pg.evaluate(STATE_FONTS)
    nr = [f for w, f in fonts if w.startswith('NO READING')]
    check('NO READING is in the plain face', nr and all('Orbit' not in f for f in nr), fonts)
    ctx.close()

    # 6. ?phone=peek shows the classic page and REMEMBERS NOTHING: the next plain load is the phone view.
    ctx = b.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    ctx.route('**/api/**', route)
    STATE.clear()
    pg = ctx.new_page()
    pg.goto(BASE + 'app?phone=peek#riverTile', wait_until='domcontentloaded')
    pg.wait_for_timeout(1500)
    peek = pg.evaluate("""() => [!!document.getElementById('pv2'), !!document.getElementById('pv2-back'),
                                 localStorage.getItem('pv2-view')]""")
    check('peek: the classic page, with the way back, and nothing stored', peek == [False, True, None], peek)
    bar = pg.evaluate("""() => { const a = document.getElementById('pv2-back-top'); if (!a) return null;
      const r = a.getBoundingClientRect(); return [document.body.firstElementChild === a, r.height >= 44,
      a.getAttribute('href')]; }""")
    check('peek (R-IV.1607(b)4): the "New phone view" bar is at the top too, 44px+', bar == [True, True, '/app?phone=v2'], bar)
    pg.goto(BASE + 'app', wait_until='domcontentloaded')
    pg.wait_for_timeout(2000)
    check('after a peek, a plain load is the phone view again', pg.evaluate("() => !!document.getElementById('r2')"))
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

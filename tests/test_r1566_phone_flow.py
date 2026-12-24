"""R-IV.1566(d)(e)2, R-IV.1574(d)3 -- piece 2: the Flow screen, wired.

Rules (each has a check): the tide word is the DESKTOP's own rule (window.__v2.tideView), never a
copy, so the two screens cannot disagree; a missing tide in session is NO DATA (a stale one is kept, dimmed, with its age) with the
reason; after hours the tide says the market is closed; unusual flow and sector flow come from
/api/flow/radar; signed out (401) those two cards say "Sign in" with a link to the hub's sign-in
that comes back to the phone view, and no figure; an empty radar is NO DATA, a stale one is kept, dimmed, with its age; no text
under 12px; the Sign in link is at least 44px tall.

Run:  python tests/test_r1566_phone_flow.py
The payloads are made-up shapes of the two routes; the tickers are index and sector funds only.
"""
import json
import os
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
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:300] if x and not c else ''))
    if not c:
        fails.append(n)


NOW = datetime.now(timezone.utc).isoformat()


def tide(nc=150e6, npp=-60e6, age=120, session='regular', none=False):
    t = None if none else {'net_call_premium': nc, 'net_put_premium': npp, 'net_volume': 1,
                           'direction': 'BULLISH', 'net_premium_delta': nc - npp, 'scope': 'market'}
    return {'tide': t, 'as_of': None if none else NOW, 'data_age_seconds': None if none else age,
            'anchor': 'provisional', 'degraded': none, 'market_session': session, 'session': session}


def radar(age=200, source='redis'):
    return {'position_flow': [],
            'watchlist_unusual': [
                {'ticker': 'XLE', 'sector': 'Energy', 'sentiment': 'BEARISH', 'pc_ratio': 2.4,
                 'total_premium': 4.2e6, 'premium_display': '$4.2M', 'change_pct': 1.1, 'divergence': True, 'unusual': True},
                {'ticker': 'IWM', 'sector': 'Index', 'sentiment': 'BULLISH', 'pc_ratio': 0.4,
                 'total_premium': 3.1e6, 'premium_display': '$3.1M', 'change_pct': 0.2, 'divergence': False, 'unusual': True}],
            'sector_flow': [
                {'etf': 'XLK', 'sentiment': 'BULLISH', 'avg_pc_ratio': 0.6, 'total_premium': 9e6, 'premium_display': '$9.0M', 'ticker_count': 7},
                {'etf': 'XLF', 'sentiment': 'NEUTRAL', 'avg_pc_ratio': 1.0, 'total_premium': 2e6, 'premium_display': '$2.0M', 'ticker_count': 3}],
            'market_pulse': {'flow_data_available': source != 'none'},
            'source': source, 'data_age_seconds': age if source != 'none' else None, 'timestamp': NOW}


STATE = {}


def route(r):
    u = r.request.url
    for key, path in (('tide', '/api/board/tide'), ('radar', '/api/flow/radar')):
        if path in u:
            body = STATE.get(key)
            if body == 401:
                return r.fulfill(status=401, content_type='application/json', body='{"detail":"no"}')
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

CARDS = """() => Array.from(document.querySelectorAll('#pv2 .pv2-screen[data-pv2-n="2"] .pv2-card'))
  .map(c => c.innerText)"""
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""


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

    # 1. Fresh reads, signed in.
    ctx, pg, errs = load(b, tide=tide(), radar=radar())
    cards = pg.evaluate(CARDS)
    check('three Flow cards', len(cards) == 3, cards)
    tc, uc, sc = (cards + ['', '', ''])[:3]
    desk = pg.evaluate("() => window.__v2.tideView(%s, null, false)" % json.dumps(tide()))
    check('the tide word is the desktop rule\'s own word (BULL FLOW here)',
          desk['word'] == 'BULL FLOW' and desk['word'] in tc, (desk, tc))
    check('the tide lean and both sides, as the desktop words them',
          desk['lean'] in tc and desk['line2'] in tc, (desk, tc))
    colour = pg.evaluate("() => getComputedStyle(document.querySelector('#pv2 .pv2-screen[data-pv2-n=\"2\"] .pv2-card .pv2-word')).color")
    check('BULL FLOW in lime', colour == 'rgb(124, 255, 107)', colour)
    check('unusual flow: both rows, the divergence named', 'XLE' in uc and 'IWM' in uc and 'against the price' in uc
          and '$4.2M' in uc, uc)
    check('R-IV.1584(c): a plain line says what "against the price" means, under the heading',
          'Against the price: the options money leans the opposite way from the stock' in uc and 'more than 0.5%' in uc, uc)
    check('sector flow: both rows with premium and count', 'XLK' in sc and '$9.0M' in sc and '7 names' in sc, sc)
    check('sector flow says it is not the whole market', 'not the whole market' in sc, sc)
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('fresh: no page errors', not errs, errs)
    ctx.close()

    # 2. Signed out: the radar answers 401. "Sign in", a link back to the phone view, no figure.
    ctx, pg, errs = load(b, tide=tide(), radar=401)
    cards = pg.evaluate(CARDS)
    check('signed out: the tide still shows (it needs no sign-in)', 'BULL FLOW' in cards[0], cards[0])
    check('signed out: unusual and sector flow say Sign in, with no figure',
          all('Sign in' in c and '$' not in c and 'NO DATA' not in c for c in cards[1:]), cards[1:])
    links = pg.evaluate("""() => Array.from(document.querySelectorAll('#pv2 .pv2-signin'))
      .map(a => [a.getAttribute('href'), a.getBoundingClientRect().height])""")
    check('the Sign in links go to the hub\'s sign-in and back to the phone view, 44px tall',
          len(links) == 2 and all(h == '/app?phone=v2' and hh >= 44 for h, hh in links), links)
    ctx.close()

    # 3. The tide 33 minutes old in session: kept, dimmed, with its age (R-IV.1583(e)).
    #    No tide after hours: market closed.
    ctx, pg, errs = load(b, tide=tide(age=2000), radar=radar())
    t0 = pg.evaluate(CARDS)[0]
    check('tide 33 min old in session: the word stays, with "33 min old" and why',
          'NO DATA' not in t0 and 'BULL FLOW' in t0 and '33 min old' in t0 and 'late during the session' in t0, t0)
    check('tide 33 min old in session: that card is dimmed',
          pg.evaluate("""() => document.querySelector('#pv2 .pv2-screen[data-pv2-n="2"] .pv2-card').classList.contains('pv2-stale')"""))
    ctx.close()
    ctx, pg, errs = load(b, tide=tide(none=True, session='after_hours'), radar=radar())
    t0 = pg.evaluate(CARDS)[0]
    check('no tide after hours: NO READING, options closed (R-IV.1602(c))',
          'NO READING' in t0 and 'Options closed · reopen 9:30 ET' in t0 and 'market closed' not in t0, t0)
    ctx.close()
    ctx, pg, errs = load(b, tide=tide(none=True), radar=radar())
    t0 = pg.evaluate(CARDS)[0]
    check('no tide in session: NO DATA', 'NO DATA' in t0, t0)
    ctx.close()

    # 4. An empty radar: NO DATA. A stale one in session: kept, dimmed, with its age.
    ctx, pg, errs = load(b, tide=tide(), radar=radar(source='none'))
    cards = pg.evaluate(CARDS)
    check('empty radar: both flow cards NO DATA', all('NO DATA' in c and 'collected' in c for c in cards[1:]), cards[1:])
    ctx.close()
    ctx, pg, errs = load(b, tide=tide(), radar=radar(age=2000))
    cards = pg.evaluate(CARDS)
    check('radar 33 min old in session: both flow cards keep their rows, with "33 min old"',
          all('NO DATA' not in c and '33 min old' in c and 'late during the session' in c for c in cards[1:]), cards[1:])
    ctx.close()

    # 5. Every read failing: three NO DATA cards, no page error.
    ctx, pg, errs = load(b)
    cards = pg.evaluate(CARDS)
    check('every read failing: three NO DATA cards', len(cards) == 3 and all('NO DATA' in c for c in cards), cards)
    check('every read failing: no page errors', not errs, errs)
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

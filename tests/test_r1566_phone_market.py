"""R-IV.1566(d)(e)1 -- piece 1: the Market screen and Home's "The Market", wired.

Rules (each has a check): the regime word comes from /api/stable/regime-strategy in the Strategy
card's colours; an unavailable or failed read shows NO DATA with its reason; a STALE read keeps the
stored word, dimmed, with its date and age in amber (R-IV.1583(e)); the index card's SPY figure is the index strip's own day %; the sectors-vs-SPY figures are
each sector's last 1-day % minus SPY's, as the desktop tile computes them; an incoherent SPY blanks
both; an index read older than 15 minutes during the session is shown dimmed with its age; no text
under 12px.

Run:  python tests/test_r1566_phone_market.py
The payloads are made-up shapes of the three routes (2026-12-02); nothing about the book.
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
SECTORS = {'XLK': -0.9, 'XLF': 0.4, 'XLE': 1.2, 'XLV': 0.1, 'XLY': -0.3, 'XLP': 0.2,
           'XLI': 0.0, 'XLB': -0.1, 'XLU': 0.6, 'XLRE': -0.5, 'XLC': -0.2}
SPY = -0.031


def strategy(stale=False, available=True):
    return {'available': available, 'unavailable_reason': None if available else 'no label stored',
            'regime_key': 'breakdown', 'regime_label': 'BREAKDOWN', 'settled_close': '2026-11-30',
            'data_freshness': {'stale': stale, 'newest_bar': '2026-11-30', 'lag_sessions': 2 if stale else 0},
            'ma200_row': {'available': True, 'side': 'BELOW', 'sessions': 8, 'pct': -0.1}}


def strip(age=60, session='regular', incoherent=()):
    vals = {'SPY': SPY, 'QQQ': -0.56, 'IWM': 0.515, 'DIA': 0.672, 'RSP': 0.457, 'SMH': -2.507}
    return {'indices': [{'symbol': s, 'kind': 'index', 'value': v, 'as_of': NOW} for s, v in vals.items()],
            'incoherent': list(incoherent), 'as_of': NOW, 'data_age_seconds': age, 'degraded': False,
            'flatline': False, 'market_session': session}


def divergence():
    return {'window': '1d', 'as_of': NOW, 'data_age_seconds': 60, 'degraded': False, 'flatline': False,
            'market_session': 'regular',
            'sectors': [{'symbol': s, 'series': [{'ts': NOW, 'value': v}]} for s, v in SECTORS.items()]}


STATE = {}


def route(r):
    u = r.request.url
    for key in ('regime-strategy', 'index-strip', 'sector-divergence'):
        if '/api/stable/' + key in u:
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

CARDS = """() => Array.from(document.querySelectorAll('#pv2 .pv2-screen[data-pv2-n="1"] .pv2-card'))
  .map(c => c.innerText)"""
HOME = "() => (document.querySelector('#pv2 [data-pv2-home=market]') || {}).innerText || ''"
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


def m(v):
    return ('+' if v >= 0 else '−') + '%.2f' % abs(v)


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. Fresh reads.
    ctx, pg, errs = load(b, **{'regime-strategy': strategy(), 'index-strip': strip(), 'sector-divergence': divergence()})
    cards = pg.evaluate(CARDS)
    check('three Market cards', len(cards) == 3, cards)
    reg, idx, sec = (cards + ['', '', ''])[:3]
    check('regime card: the stored word', 'BREAKDOWN' in reg, reg)
    colour = pg.evaluate("() => getComputedStyle(document.querySelector('#pv2 .pv2-screen[data-pv2-n=\"1\"] .pv2-card .pv2-word')).color")
    check('regime word in the Strategy card\'s vermilion for a bear key', colour == 'rgb(255, 92, 51)', colour)
    check('regime card: SPY below its 200-day for 8 sessions, -0.1%',
          'below its 200-day line for 8 sessions' in reg and '−0.1%' in reg, reg)
    check('regime card: dated by the settled close', 'close of' in reg and '11/30' in reg, reg)
    check('index card: SPY is the strip\'s own day %', m(SPY) + '%' in idx, idx)
    nbars = pg.evaluate("() => Array.from(document.querySelectorAll('#pv2 .pv2-screen[data-pv2-n=\"1\"] .pv2-card'))"
                        ".map(c => c.querySelectorAll('.pv2-bars-row').length)")
    check('index card six bars, sector card eleven', nbars == [0, 6, 11], nbars)
    rel = sorted(((s, v - SPY) for s, v in SECTORS.items()), key=lambda t: -t[1])
    beating = sum(1 for _, v in rel if v > 0)
    check('sector card: "%d of 11" beating SPY, by sector minus SPY' % beating, '%d of 11' % beating in sec, sec)
    check('sector card: leader %s and laggard %s with their gaps' % (rel[0][0], rel[-1][0]),
          (rel[0][0] + ' ' + m(rel[0][1])) in sec and (rel[-1][0] + ' ' + m(rel[-1][1])) in sec, sec)
    home = pg.evaluate(HOME)
    check('Home "The Market": the word, SPY and the sector count',
          'BREAKDOWN' in home and ('SPY ' + m(SPY) + '%') in home and ('%d of 11 sectors' % beating) in home, home)
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('fresh: no page errors', not errs, errs)
    ctx.close()

    # 2. R-IV.1583(e): the regime read says it is stale. The stored word STAYS, dimmed, with its date
    #    and age in amber; NO DATA is only for a read that failed or returned nothing.
    ctx, pg, errs = load(b, **{'regime-strategy': strategy(stale=True), 'index-strip': strip(), 'sector-divergence': divergence()})
    reg = pg.evaluate(CARDS)[0]
    check('stale regime: the stored word, not NO DATA', 'BREAKDOWN' in reg and 'NO DATA' not in reg, reg)
    check('stale regime: dated and aged in plain words', 'as of Mon, 11/30, 2 sessions old' in reg, reg)
    dim = pg.evaluate("""() => { const c = document.querySelector('#pv2 .pv2-screen[data-pv2-n="1"] .pv2-card');
      return [c.classList.contains('pv2-stale'), getComputedStyle(c.querySelector('.pv2-word')).opacity,
              getComputedStyle(c.querySelector('.pv2-staleage')).color]; }""")
    check('stale regime: the card is dimmed and its age line amber', dim == [True, '0.5', 'rgb(245, 165, 36)'], dim)
    home = pg.evaluate(HOME)
    check('stale regime: Home keeps the word, dimmed, says "regime as of", and keeps the current SPY figure',
          'BREAKDOWN' in home and 'NO DATA' not in home and 'regime as of Mon, 11/30' in home and m(SPY) in home, home)
    check('stale regime: the Home word is dimmed',
          pg.evaluate("() => getComputedStyle(document.querySelector('#pv2 [data-pv2-home=market] .pv2-word')).opacity") == '0.5')
    ctx.close()

    # 3. Unavailable, and failed.
    ctx, pg, errs = load(b, **{'regime-strategy': strategy(available=False), 'index-strip': strip(), 'sector-divergence': divergence()})
    check('unavailable regime: NO DATA with the server\'s reason', 'no label stored' in pg.evaluate(CARDS)[0], pg.evaluate(CARDS)[0])
    ctx.close()
    ctx, pg, errs = load(b)
    cards = pg.evaluate(CARDS)
    check('every read failing: three NO DATA cards', len(cards) == 3 and all('NO DATA' in c for c in cards), cards)
    check('every read failing: no page errors', not errs, errs)
    ctx.close()

    # 4. An index read 2,000 s old during the session: shown, dimmed, with its age (R-IV.1583(e)).
    #    After hours the same age is simply shown, marked market closed.
    ctx, pg, errs = load(b, **{'regime-strategy': strategy(), 'index-strip': strip(age=2000), 'sector-divergence': divergence()})
    idx = pg.evaluate(CARDS)[1]
    check('index 33 min old in session: the figures stay, with "33 min old" and why',
          'NO DATA' not in idx and m(SPY) + '%' in idx and '33 min old' in idx and 'late during the session' in idx, idx)
    check('index 33 min old in session: that card is dimmed',
          pg.evaluate("""() => Array.from(document.querySelectorAll('#pv2 .pv2-screen[data-pv2-n="1"] .pv2-card'))
            .map(c => c.classList.contains('pv2-stale'))""") == [False, True, False])
    ctx.close()
    ctx, pg, errs = load(b, **{'regime-strategy': strategy(), 'index-strip': strip(age=2000, session='after_hours'),
                               'sector-divergence': divergence()})
    idx = pg.evaluate(CARDS)[1]
    check('index 33 min old after hours: shown, marked regular session closed (R-IV.1602(c))', 'NO DATA' not in idx and 'Regular session closed' in idx, idx)
    ctx.close()

    # 5. SPY flagged incoherent: the index and sector cards both refuse to draw it.
    ctx, pg, errs = load(b, **{'regime-strategy': strategy(), 'index-strip': strip(incoherent=['SPY']),
                               'sector-divergence': divergence()})
    cards = pg.evaluate(CARDS)
    check('incoherent SPY: index and sector cards say NO DATA', 'NO DATA' in cards[1] and 'NO DATA' in cards[2], cards)
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

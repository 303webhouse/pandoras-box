"""R-IV.1566(e)6 / R-IV.1583 -- piece 6: the Levels screen.

Rules (each has a check): PYTHIA's VAL/POC/VAH come from /api/board/levels/{ticker} for the index
strip's six ETFs; price is the index strip's own `extra`; where price sits is ABOVE VALUE (over
VAH), BELOW VALUE (under VAL) or IN VALUE, in lime / vermilion / white, SPY's as the big word;
each row draws the value area, POC, the opening range and the price dot in order, and says when
its levels were set; a ticker without levels, or with degraded ones, keeps its row and says why;
an incoherent price is not placed; the levels are read at most every four minutes, three at a
time; no text under 12px.

Build 9 (R-IV.1587(c)): the PRIOR DAY HIGH AND LOW card reads /api/board/prior-day/{ticker}
(signed in) and places the same price ABOVE the prior high, INSIDE the range or BELOW the prior
low; a bar older than the prior session is shown dimmed with its own date; a ticker with no bar
or a failed read keeps its row and says why; signed out it asks to sign in; at most every ten
minutes.

Run:  python tests/test_r1566_phone_levels.py
The payloads are made-up figures in the routes' own shapes (2026-12-04); nothing about the book.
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
LV = {   # val, poc, vah, ib_low, ib_high
    'SPY': (733.11, 733.14, 735.24, 733.05, 736.18),
    'QQQ': (659.84, 659.88, 662.79, 659.48, 663.95),
    'IWM': (276.94, 276.96, 277.82, 276.83, 278.24),
    'DIA': (509.0, 510.0, 511.0, 508.5, 511.5),
    'SMH': (300.0, 301.0, 302.0, 299.0, 303.0),
}
PRICE = {'SPY': 730.21, 'QQQ': 661.0, 'IWM': 278.4, 'DIA': 510.29, 'SMH': 305.0, 'RSP': 190.0}


def levels(tk, degraded=False):
    if tk == 'RSP':
        return {'ticker': 'RSP', 'available': False, 'levels': None, 'as_of': None, 'degraded': True}
    v = LV[tk]
    return {'ticker': tk, 'available': True, 'degraded': degraded, 'as_of': NOW, 'data_age_seconds': 60,
            'levels': {'val': v[0], 'poc': v[1], 'vah': v[2], 'ib_low': v[3], 'ib_high': v[4],
                       'price_at_event': v[0], 'last_event': 'val_cross_below', 'status': 'degraded' if degraded else 'ok'}}


def strip(incoherent=()):
    return {'indices': [{'symbol': s, 'kind': 'index', 'value': 0.1, 'extra': p, 'prior_close': p, 'as_of': NOW}
                        for s, p in PRICE.items()],
            'incoherent': list(incoherent), 'as_of': NOW, 'data_age_seconds': 60, 'degraded': False,
            'flatline': False, 'market_session': 'regular'}


PRIOR = {   # high, low, session, degraded
    'SPY': (740.24, 733.44, '2026-12-03', False),
    'QQQ': (671.01, 659.50, '2026-12-03', False),
    'IWM': (276.78, 272.35, '2026-12-03', False),
    'RSP': (190.5, 188.2, '2026-12-01', True),
}


def prior(tk):
    if tk not in PRIOR:
        return {'ticker': tk, 'available': False, 'degraded': True, 'as_of': None}
    h, l, d, old = PRIOR[tk]
    return {'ticker': tk, 'available': True, 'high': h, 'low': l, 'close': (h + l) / 2, 'session': d,
            'prior_session': '2026-12-03', 'degraded': old, 'anchor': 'close', 'as_of': d + 'T21:00:00+00:00'}


STATE = {}
ASKED = []
PRIOR_ASKED = []


def route(r):
    u = r.request.url
    if '/api/board/prior-day/' in u:
        tk = u.split('/api/board/prior-day/')[1].split('?')[0]
        PRIOR_ASKED.append(tk)
        st = STATE.get('prior_status', 200)
        if st != 200 or tk == 'SMH':
            return r.fulfill(status=st if st != 200 else 500, content_type='application/json', body='{}')
        p = prior(tk)
        if STATE.get('spy_old') and tk == 'SPY':
            p.update(session='2026-12-02', degraded=True)
        return r.fulfill(status=200, content_type='application/json', body=json.dumps(p))
    if '/api/board/levels/' in u:
        tk = u.split('/api/board/levels/')[1].split('?')[0]
        ASKED.append(tk)
        if STATE.get('levels_fail'):
            return r.fulfill(status=500, content_type='application/json', body='{}')
        return r.fulfill(status=200, content_type='application/json',
                         body=json.dumps(levels(tk, degraded=tk in STATE.get('degraded', ()))))
    if '/api/stable/index-strip' in u:
        return r.fulfill(status=200, content_type='application/json', body=json.dumps(STATE.get('strip', strip())))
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

SCR = '#pv2 .pv2-screen[data-pv2-n="6"]'
CARDS = "() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')).map(c => c.innerText)"
ROWS = ("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')[0].querySelectorAll('.pv2-lv'))"   # the levels card only
        ".map(r => r.innerText.replace(/\\s+/g, ' ').trim())")
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""


def load(b, clock=False, **state):
    STATE.clear()
    STATE.update(state)
    del ASKED[:]
    del PRIOR_ASKED[:]
    ctx = b.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    ctx.route('**/api/**', route)
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    if clock:
        pg.clock.install()
    pg.goto(BASE + 'v2.html?phone=old', wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
    pg.wait_for_timeout(2500)
    return ctx, pg, errs


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. Fresh.
    ctx, pg, errs = load(b)
    cards = pg.evaluate(CARDS)
    check('two cards: PYTHIA levels and the prior day, neither "Not wired yet"',
          len(cards) == 2 and 'PYTHIA LEVELS' in cards[0] and 'PRIOR DAY HIGH AND LOW' in cards[1]
          and not any('Not wired yet' in c for c in cards), cards)
    check('prior day: SPY under its prior low is BELOW, with its price', 'BELOW' in cards[1] and 'SPY 730.21' in cards[1], cards[1])
    pbig = pg.evaluate("() => getComputedStyle(document.querySelectorAll('" + SCR + " .pv2-card')[1].querySelector('.pv2-word')).color")
    check('prior day: BELOW in vermilion', pbig == 'rgb(255, 92, 51)', pbig)
    prows = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')[1].querySelectorAll('.pv2-lv')).map(r => r.innerText.replace(/\\s+/g, ' ').trim())")
    check('prior day rows: below, inside, above, with the prior high and low',
          prows[:3] == ['SPY below · 730.21 H 740.24 · L 733.44', 'QQQ inside · 661.00 H 671.01 · L 659.50',
                        'IWM above · 278.40 H 276.78 · L 272.35'], prows[:3])
    check('prior day: no bar, a failed read and an older bar each keep their row and say so',
          prows[3:] == ['DIA no daily bar stored', 'SMH the read failed', 'RSP inside · 190.00 H 190.50 · L 188.20 · from Tue 12/1'], prows[3:])
    check('prior day: the age line names the prior session', 'prior session Thu 12/3' in cards[1], cards[1])
    check('prior day: all six read once', sorted(PRIOR_ASKED) == sorted(['SPY', 'QQQ', 'IWM', 'DIA', 'SMH', 'RSP']), PRIOR_ASKED)
    check('SPY under its VAL: BELOW VALUE is the big word, with its price', 'BELOW VALUE' in cards[0] and 'SPY 730.21' in cards[0], cards[0])
    big = pg.evaluate("() => getComputedStyle(document.querySelector('" + SCR + " .pv2-card .pv2-word')).color")
    check('BELOW VALUE in vermilion', big == 'rgb(255, 92, 51)', big)
    rows = pg.evaluate(ROWS)
    check('six rows, in the index strip\'s order', [r.split(' ')[0] for r in rows] == ['SPY', 'QQQ', 'IWM', 'DIA', 'SMH', 'RSP'], rows)
    check('each placed row: where, price, VAL/POC/VAH and when they were set',
          rows[0].startswith('SPY below value · 730.21') and 'VAL 733.11 · POC 733.14 · VAH 735.24 · set ' in rows[0]
          and rows[1].startswith('QQQ in value · 661.00') and rows[2].startswith('IWM above value · 278.40'), rows[:3])
    check('a ticker with no levels keeps its row and says why', rows[5] == 'RSP no PYTHIA levels stored', rows[5])
    geo = pg.evaluate("""() => { const l = document.querySelector('""" + SCR + """ .pv2-lv .pv2-ladder');
      const x = (sel) => { const e = l.querySelector(sel); return e ? parseFloat(e.style.left) : null; };
      const va = l.querySelector('.pv2-va');
      return { va0: parseFloat(va.style.left), va1: parseFloat(va.style.left) + parseFloat(va.style.width),
               poc: x('.pv2-poc'), price: x('b') }; }""")
    check('the SPY ladder: price dot left of the value area, POC inside it',
          geo['price'] < geo['va0'] < geo['poc'] < geo['va1'], geo)
    tones = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-lv .pv2-ladder b')).map(b => getComputedStyle(b).backgroundColor)")
    check('price dots: below vermilion, in value white, above lime',
          tones[:3] == ['rgb(255, 92, 51)', 'rgb(226, 232, 240)', 'rgb(124, 255, 107)'], tones)
    check('read three at a time is still all six', sorted(ASKED) == sorted(['SPY', 'QQQ', 'IWM', 'DIA', 'SMH', 'RSP']), ASKED)
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('fresh: no page errors', not errs, errs)
    ctx.close()

    # 2. Degraded levels for QQQ, and an incoherent SPY price.
    ctx, pg, errs = load(b, degraded=('QQQ',), strip=strip(incoherent=['SPY']))
    rows = pg.evaluate(ROWS)
    c0 = pg.evaluate(CARDS)[0]
    check('degraded QQQ levels: the row says so, no figures', rows[1] == 'QQQ PYTHIA reports these levels degraded', rows[1])
    check('incoherent SPY price: not placed, the levels still shown', rows[0].startswith('SPY no price')
          and 'VAL 733.11' in rows[0] and 'BELOW VALUE' not in c0 and 'no trustworthy price' in c0, [rows[0], c0])
    ctx.close()

    # 2b. SPY's newest bar is older than the prior session: dimmed, with its date. Signed out: sign in.
    ctx, pg, errs = load(b, spy_old=True)
    c1 = pg.evaluate(CARDS)[1]
    dim = pg.evaluate("() => document.querySelectorAll('" + SCR + " .pv2-card')[1].classList.contains('pv2-stale')")
    check('an older SPY bar: the prior-day card is dimmed and names the stored day', dim and 'Wed 12/2' in c1, [dim, c1])
    ctx.close()
    ctx, pg, errs = load(b, prior_status=401)
    c1 = pg.evaluate(CARDS)[1]
    check('signed out: the prior-day card asks to sign in, the levels card still draws',
          'This needs you signed in' in c1 and 'PYTHIA LEVELS' in pg.evaluate(CARDS)[0], c1)
    ctx.close()

    # 3. Every levels read failing: NO DATA with the reason; the prior-day card still there.
    ctx, pg, errs = load(b, levels_fail=True)
    cards = pg.evaluate(CARDS)
    check('every levels read failing: NO DATA, and the prior-day card', len(cards) == 2 and 'NO DATA' in cards[0]
          and 'No PYTHIA levels could be read' in cards[0], cards)
    check('failing: no page errors', not errs, errs)
    ctx.close()

    # 4. Read at most every four minutes: the minute refreshes move prices, not the levels reads.
    ctx, pg, errs = load(b, clock=True)
    first = len(ASKED)
    pg.clock.run_for('03:00')
    pg.wait_for_timeout(500)
    mid = len(ASKED)
    pg.clock.run_for('01:30')
    pg.wait_for_timeout(1000)
    check('levels read once at load, not again within four minutes, again after',
          first == 6 and mid == 6 and len(ASKED) == 12, [first, mid, len(ASKED)])
    p_mid = len(PRIOR_ASKED)
    pg.clock.run_for('06:00')
    pg.wait_for_timeout(1000)
    check('prior day read once at load, not within ten minutes, again after',
          p_mid == 6 and len(PRIOR_ASKED) == 12, [p_mid, len(PRIOR_ASKED)])
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

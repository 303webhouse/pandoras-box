"""R-IV.1566(e)5 / R-IV.1583 -- piece 5: the Breadth and Leaders screen.

Rules (each has a check): breadth is /api/stable/regime's own block, the share above the 50-day as
the big number in the desktop gauge colours (60%+ lime, 40% or less vermilion, between teal), the
universe said (the themed watchlist and its size), the 20/50/200-day shares as bars, highs, lows and
3% moves as chips, dated by the settled close; a breadth read sessions behind is kept, dimmed, with
its date and age; movers are the top three each way from /api/stable/movers, said to be the whole
market's screen, late only past the job's own 30-minute bound in session; themes are the nightly
top five by rank with status colours as the desktop; a failed or degraded read is NO DATA; no text
under 12px.

Run:  python tests/test_r1566_phone_breadth.py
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


def regime(lag=0, degraded=False, p50=33.5):
    return {'regime_label': 'RISK-OFF', 'regime_scope': 'themed watchlist (248 names)',
            'breadth': {'total': 248, 'up_3': 72, 'down_3': 20, 'new_high_20d': 51, 'new_high_52w': 10,
                        'new_low_20d': 13, 'new_low_52w': 3, 'pct_above_50dma': p50, 'pct_above_200dma': 29.4,
                        'pct_above_20dma': 68.5},
            'anchor_lag': {'metrics_date': '2026-12-03', 'sessions_behind': lag},
            'degraded_reason': None, 'metrics_date': '2026-12-03', 'as_of': NOW, 'degraded': degraded, 'flatline': False}


def movers(age=250, session='regular'):
    g = [('ATRC', 19.3, None), ('DOCU', 17.459, None), ('S', 14.325, 'Software Infrastructure'), ('TTAN', 12.9, None)]
    l = [('CBRS', -15.387, None), ('WULF', -14.186, 'Crypto Equities'), ('IREN', -12.0, 'Crypto Equities'), ('X', -9.0, None)]
    row = lambda side, i, t: {'side': side, 'rank': i + 1, 'ticker': t[0], 'pct': t[1], 'price': 10.0, 'theme': t[2], 'as_of': NOW}
    return {'gainers': [row('gainer', i, t) for i, t in enumerate(g)], 'losers': [row('loser', i, t) for i, t in enumerate(l)],
            'as_of': NOW, 'data_age_seconds': age, 'degraded': False, 'flatline': False, 'market_session': session}


def themes():
    t = [('Quantum', 2, 89.3, -3.71, 'DOMINANT'), ('Robotics', 1, 100.0, 0.0, 'DOMINANT'), ('Biotech', 3, 65.3, 2.5, 'EMERGING'),
         ('Power/Grid', 4, 59.9, -1.2, 'DETERIORATING'), ('Software Infrastructure', 5, 57.1, None, 'DETERIORATING'),
         ('Optics', 7, 43.6, -0.4, 'DETERIORATING')]
    return {'date': '2026-12-03', 'count': 21, 'as_of': NOW, 'degraded': False, 'flatline': False,
            'themes': [{'theme': n, 'rank': r, 'score': s, 'score_1d_delta': d, 'status': st, 'n_names': 9} for n, r, s, d, st in t]}


STATE = {}


def route(r):
    u = r.request.url
    for key in ('stable/regime', 'stable/movers', 'stable/themes'):
        if u.split('?')[0].endswith('/api/' + key):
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

SCR = '#pv2 .pv2-screen[data-pv2-n="4"]'
CARDS = "() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')).map(c => c.innerText)"
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""
WORDS = "() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card .pv2-word')).map(w => getComputedStyle(w).color)"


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


ALL = lambda **k: {'stable/regime': k.get('rg', regime()), 'stable/movers': k.get('mv', movers()), 'stable/themes': k.get('th', themes())}

with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. All three fresh.
    ctx, pg, errs = load(b, **ALL())
    cards = pg.evaluate(CARDS)
    check('three cards on Breadth and Leaders, none "Not wired yet"',
          len(cards) == 3 and not any('Not wired yet' in c for c in cards), cards)
    bc, mc, tc = (cards + ['', '', ''])[:3]
    check('breadth: 34% above the 50-day, of the 248 names on the themed watchlist',
          '34%' in bc and 'above their 50-day average' in bc and 'Of the 248 names on the themed watchlist' in bc, bc)
    check('breadth: the watchlist\'s own word is said', 'reads RISK-OFF' in bc, bc)
    check('breadth: three bars, 20d 69%, 50d 34%, 200d 29%',
          pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')[0].querySelectorAll('.pv2-bars-row')).map(r => r.innerText.replace(/\\s+/g, ' ').trim())")
          == ['20d 69%', '50d 34%', '200d 29%'])
    check('breadth chips: highs and lows over 20 days and 52 weeks, and 3% moves',
          '20-day highs 51 · lows 13' in bc and '52-week highs 10 · lows 3' in bc and 'Up 3%+ 72 · down 3%+ 20' in bc, bc)
    check('breadth: dated by the settled close', 'close of Thu, 12/3' in bc, bc)
    cols = pg.evaluate(WORDS)
    check('34% in vermilion (40% or less), the biggest gainer in lime', cols[:2] == ['rgb(255, 92, 51)', 'rgb(124, 255, 107)'], cols)
    check('movers: the biggest gainer as the big figure', '+19.3%' in mc and 'ATRC, the biggest gainer today' in mc, mc)
    rows = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')[1].querySelectorAll('.pv2-line')).map(r => r.innerText.replace(/\\s+/g, ' ').trim())")
    check('movers: three up and three down, with themes where served',
          len(rows) == 6 and rows[2] == 'S +14.3% Software Infrastructure' and rows[4].startswith('WULF −14.2%') and 'TTAN' not in mc and 'X ' not in mc, rows)
    check('movers: the universe is said', 'whole market, price $2+ and volume 500k+' in mc, mc)
    check('themes: the top-ranked theme leads (ranked by rank, not by payload order)',
          'ROBOTICS' in tc and 'leads 21 themes, dominant' in tc, tc)
    trows = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')[2].querySelectorAll('.pv2-line')).map(r => r.innerText.replace(/\\s+/g, ' ').trim())")
    check('themes: the top five by rank, score and change', len(trows) == 5 and trows[0].startswith('1. Robotics DOMINANT 100')
          and trows[1] == '2. Quantum DOMINANT 89 −3.7' and trows[4].startswith('5. Software Infrastructure') and 'Optics' not in tc, trows)
    tones = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')[2].querySelectorAll('.pv2-line')).map(r => getComputedStyle(r.querySelector('.pv2-small')).color)")
    check('themes: DOMINANT lime, EMERGING teal, DETERIORATING vermilion',
          tones[:4] == ['rgb(124, 255, 107)', 'rgb(124, 255, 107)', 'rgb(20, 184, 166)', 'rgb(255, 92, 51)'], tones)
    check('themes: dated, and the score explained', 'close of Thu, 12/3' in tc and 'score out of 100' in tc, tc)
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('fresh: no page errors', not errs, errs)
    ctx.close()

    # 2. Breadth two sessions behind: kept, dimmed, with its date and age (R-IV.1583(e)).
    ctx, pg, errs = load(b, **ALL(rg=regime(lag=2)))
    bc = pg.evaluate(CARDS)[0]
    check('breadth two sessions behind: the figure stays, "as of Thu, 12/3, 2 sessions old"',
          '34%' in bc and 'NO DATA' not in bc and 'as of Thu, 12/3, 2 sessions old' in bc, bc)
    check('breadth two sessions behind: dimmed',
          pg.evaluate("() => document.querySelector('" + SCR + " .pv2-card').classList.contains('pv2-stale')"))
    ctx.close()

    # 3. Movers 20 minutes old in session: fresh by the job's own 30-minute bound. 40 minutes: late.
    ctx, pg, errs = load(b, **ALL(mv=movers(age=1200)))
    mc = pg.evaluate(CARDS)[1]
    check('movers 20 min old in session: not late (30-minute bound)', 'late' not in mc and 'NO DATA' not in mc, mc)
    ctx.close()
    ctx, pg, errs = load(b, **ALL(mv=movers(age=2400)))
    mc = pg.evaluate(CARDS)[1]
    check('movers 40 min old in session: kept, dimmed, "40 min old"', 'ATRC' in mc and '40 min old' in mc and 'late during the session' in mc, mc)
    ctx.close()

    # 4. Failures.
    ctx, pg, errs = load(b, **ALL(rg=regime(degraded=True)))
    check('breadth degraded: NO DATA', 'NO DATA' in pg.evaluate(CARDS)[0], pg.evaluate(CARDS)[0])
    ctx.close()
    ctx, pg, errs = load(b)
    cards = pg.evaluate(CARDS)
    check('every read failing: three NO DATA cards with reasons',
          len(cards) == 3 and all('NO DATA' in c and 'read failed' in c for c in cards), cards)
    check('failing: no page errors', not errs, errs)
    ctx.close()

    # 5. A 65% share is lime; 50% is teal.
    ctx, pg, errs = load(b, **ALL(rg=regime(p50=65.0)))
    c1 = pg.evaluate(WORDS)[0]
    ctx.close()
    ctx, pg, errs = load(b, **ALL(rg=regime(p50=50.0)))
    c2 = pg.evaluate(WORDS)[0]
    ctx.close()
    check('65% lime, 50% teal (the desktop gauge thresholds)', [c1, c2] == ['rgb(124, 255, 107)', 'rgb(20, 184, 166)'], [c1, c2])

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

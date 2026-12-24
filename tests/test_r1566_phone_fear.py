"""R-IV.1566(e)4 / R-IV.1583 -- piece 4: the Fear and Crowd screen and Home's "What options charge".

Rules (each has a check): the fear word, basis and lean colour come from /api/fear-price as the
desktop FEAR PRICE tile reads them; each index's implied-minus-realized gap is a centred bar, RICH
(positive) teal and CHEAP grey, an index with no reading keeps its row and says so; the VIX curve,
put demand and SPY move ride as chips; the crowd word is /api/crowd's headline without its "CROWD"
prefix, a crowded side in teal; both gauges sit on one axis, bears crowded left, so a high FUTURES
percentile plots right and a high PUT/CALL percentile plots left; FINRA is named wherever its short
interest shows; double-encoded server text ("Â·") is repaired and other text left alone; a failed
or sample read is NO DATA; no text under 12px.

Run:  python tests/test_r1566_phone_fear.py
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
MOJI_DOT = 'Â·'              # "·" encoded as UTF-8 and read back as Windows-1252
MOJI_ARROW = 'â†’'      # "→" the same way


def fear(mock=False, basis='implied under realized by 11.2 points, 2 of 3 indices'):
    return {'live': True, 'headline': 'PREMIUM CHEAP', 'headline_lean': 'notable', 'headline_basis': basis,
            'gaps': [{'ticker': 'SPY', 'pts': -6.2}, {'ticker': 'QQQ', 'pts': 3.4}, {'ticker': 'IWM', 'pts': None}],
            'curve': {'label': 'UPWARD', 'tenors': ['9D', '1M', '3M', '6M'], 'values': [22.3, 21.28, 22.0, 23.1]},
            'skew': {'value': 155.07, 'pct': 90, 'pct_label': '90th'},
            'expected_move': {'available': True, 'label': 'SPY MOVE ' + MOJI_ARROW + ' next event',
                              'value': 'Â±$4 ' + MOJI_DOT + ' Â±0.6%', 'days': '0d', 'approx': True},
            'settled_close': '2026-12-04', 'caption': 'implied minus 20d realized ' + MOJI_DOT + ' display only',
            'as_of': NOW, **({'_mock': True} if mock else {})}


def crowd(rows=('PUT/CALL', 'FUTURES', 'SHORT INT')):
    allr = {
        'PUT/CALL': {'key': 'PUT/CALL', 'sub': 'UW FLOW ' + MOJI_DOT + ' 5D ' + MOJI_DOT + ' 20 tickers', 'value': '0.88',
                     'pct': 17, 'pct_label': '17th', 'thin': False, 'as_of': '2026-12-04', 'history_n': 59},
        'FUTURES': {'key': 'FUTURES', 'sub': 'CFTC ' + MOJI_DOT + ' ES+NQ', 'value': 'net -241,374', 'pct': 100,
                    'pct_label': '100th', 'thin': False, 'as_of': '2026-11-24'},
        'SHORT INT': {'key': 'SHORT INT', 'value': '2.48', 'pct': None, 'thin': True, 'crowded_short': False,
                      'symbol': 'SPY', 'settlement_date': '2026-10-15', 'attribution': 'Source: FINRA'},
    }
    return {'live': True, 'headline': 'CROWD BULLS CROWDED', 'headline_lean': 'notable',
            'headline_basis': '1 at a bulls-crowded extreme, 1 of 2 live rows',
            'rows': [allr[k] for k in rows], 'settled_close': '2026-12-04', 'as_of': NOW}


STATE = {}
HELD = []


def route(r):
    u = r.request.url
    if '/api/fear-price' in u and STATE.get('hang'):
        HELD.append(r)                  # not answered until the check is done: a read that hangs
        return None
    for key in ('fear-price', 'crowd'):
        if '/api/' + key in u:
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

SCR = '#pv2 .pv2-screen[data-pv2-n="3"]'
CARDS = "() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')).map(c => c.innerText)"
HOME = "() => (document.querySelector('#pv2 [data-pv2-home=fear]') || {}).innerText || ''"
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

    # 1. Both reads fresh.
    ctx, pg, errs = load(b, **{'fear-price': fear(), 'crowd': crowd()})
    cards = pg.evaluate(CARDS)
    check('two cards on Fear and Crowd, neither "Not wired yet"',
          len(cards) == 2 and not any('Not wired yet' in c for c in cards), cards)
    fc, cc = (cards + ['', ''])[:2]
    check('fear card: the word and its basis', 'PREMIUM CHEAP' in fc and 'implied under realized by 11.2 points' in fc, fc)
    col = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card .pv2-word')).map(w => getComputedStyle(w).color)")
    # R-IV.1637(d): PREMIUM CHEAP is tagged notable by the backend, so it is teal, never lime.
    check('fear word in teal for PREMIUM CHEAP (notable), crowd word in teal for a crowded side',
          col == ['rgb(20, 184, 166)', 'rgb(20, 184, 166)'], col)
    bars = pg.evaluate("""() => Array.from(document.querySelectorAll('""" + SCR + """ .pv2-card')[0].querySelectorAll('.pv2-bars-row'))
      .map(r => [r.innerText.replace(/\\s+/g, ' ').trim(), (r.querySelector('i').getAttribute('style') || '')])""")
    check('three gap rows: SPY and QQQ with their points, IWM kept with a dash',
          [x[0] for x in bars] == ['SPY −6.2', 'QQQ +3.4', 'IWM —'], bars)
    check('a RICH gap (QQQ +3.4) is a teal bar right of centre, a CHEAP gap (SPY) a grey bar left of it',
          'left:50%' in bars[1][1] and '20, 184, 166' in pg.evaluate("""() => getComputedStyle(document.querySelectorAll('"""
            + SCR + """ .pv2-card')[0].querySelectorAll('.pv2-bars-row i')[1]).backgroundColor""")
          and 'left:50%' not in bars[0][1] and '139, 152, 173' in pg.evaluate("""() => getComputedStyle(document.querySelectorAll('"""
            + SCR + """ .pv2-card')[0].querySelectorAll('.pv2-bars-row i')[0]).backgroundColor""")
          and bars[2][1] == '', bars)
    check('the gap scale is labelled CHEAP and RICH', 'CHEAP' in fc and 'RICH' in fc, fc)
    check('fear chips: VIX curve, put demand, SPY move (repaired text)',
          'VIX curve UPWARD' in fc and 'Put demand 90th' in fc and 'SPY move ≈ ±$4 · ±0.6% · 0d' in fc, fc)
    allv = pg.evaluate("() => document.getElementById('pv2').innerText")
    check('no double-encoded text anywhere on the view', 'Â' not in allv and 'â†' not in allv)
    check('crowd card: the word without its CROWD prefix, and its basis',
          'BULLS CROWDED' in cc and 'CROWD BULLS' not in cc and '1 at a bulls-crowded extreme' in cc, cc)
    check('crowd card: the one axis, bears crowded left', '◀ BEARS CROWDED' in cc and 'BULLS CROWDED ▶' in cc, cc)
    dots = pg.evaluate("""() => Array.from(document.querySelectorAll('""" + SCR + """ .pv2-gauge')).map(g => {
      const b = g.querySelector('b'); return b ? b.style.left : null; })""")
    check('one axis: futures at the 100th (most long) plots at 100%; put/call at the 17th (few puts, the bulls side) '
          'plots at 100 - 17 = 83%, right of centre', [float(d.rstrip('%')) for d in dots] == [100.0, 83.0], dots)
    check('the gauges say what they read: futures net and as-of, put/call over 5 days',
          'net -241,374' in cc and 'as of Tue, 11/24' in cc and '0.88 over 5 days' in cc, cc)
    check('short interest is shown with FINRA named on the face',
          'SPY short interest 2.48 days to cover' in cc and 'Source: FINRA' in cc, cc)
    home = pg.evaluate(HOME)
    check('Home "What options charge": the fear word, the crowd and put demand',
          'PREMIUM CHEAP' in home and 'Crowd: bulls crowded' in home and 'Put demand 90th' in home
          and 'Not wired yet' not in home, home)
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('fresh: no page errors', not errs, errs)
    ctx.close()

    # 2. Both reads fail: NO DATA on both cards and on Home, in the plain face.
    ctx, pg, errs = load(b)
    cards = pg.evaluate(CARDS)
    check('both reads failing: two NO DATA cards with the reason',
          len(cards) == 2 and 'NO DATA' in cards[0] and 'fear price read failed' in cards[0]
          and 'NO DATA' in cards[1] and 'crowd read failed' in cards[1], cards)
    check('both reads failing: Home says NO DATA', 'NO DATA' in pg.evaluate(HOME), pg.evaluate(HOME))
    fonts = pg.evaluate("() => Array.from(document.querySelectorAll('#pv2 .pv2-nodata')).map(e => getComputedStyle(e).fontFamily)")
    check('every NO DATA word in the plain face (R-IV.1580(g))', fonts and all('Orbit' not in f for f in fonts), fonts)
    check('failing: no page errors', not errs, errs)
    ctx.close()

    # 3. A sample payload is never drawn as a reading; a missing row is said to be missing; text that
    #    only LOOKS double-encoded is left as it is.
    ctx, pg, errs = load(b, **{'fear-price': fear(mock=True, basis='pâté test'), 'crowd': crowd(rows=('PUT/CALL',))})
    cards = pg.evaluate(CARDS)
    check('a sample fear payload: NO DATA, and none of its figures',
          'NO DATA' in cards[0] and 'sample' in cards[0] and 'PREMIUM' not in cards[0], cards[0])
    check('a crowd read without its futures row says so, and still draws put/call',
          'did not include this row' in cards[1] and '0.88 over 5 days' in cards[1], cards[1])
    ctx.close()
    ctx, pg, errs = load(b, **{'fear-price': fear(basis='pâté test'), 'crowd': crowd()})
    check('text that is not double-encoded is left alone', 'pâté test' in pg.evaluate(CARDS)[0], pg.evaluate(CARDS)[0])
    check('no page errors', not errs, errs)
    ctx.close()

    # 4. A read that never answers holds only its own screen: Market and Backdrop still paint.
    ctx, pg, errs = load(b, hang=True, crowd=crowd())
    painted = pg.evaluate("""() => [1, 3, 7].map(n => document.querySelectorAll(
      '#pv2 .pv2-screen[data-pv2-n="' + n + '"] .pv2-card').length)""")
    fear_txt = pg.evaluate("() => document.querySelector('#pv2 .pv2-screen[data-pv2-n=\"3\"]').innerText")
    check('a hanging fear read leaves Fear and Crowd at "Loading" but Market (3 cards) and Backdrop (4) painted',
          painted == [3, 1, 4] and 'Loading' in fear_txt and 'NO DATA' not in fear_txt, [painted, fear_txt])
    for r in HELD:
        r.fulfill(status=500, content_type='application/json', body='{}')
    pg.wait_for_timeout(300)
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

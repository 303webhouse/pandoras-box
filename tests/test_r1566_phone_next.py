"""R-IV.1566(e)7 / R-IV.1583 -- piece 7: the Next screen (the next 10 sessions) and Home's What's Next.

Rules (each has a check): the screen reads /api/event-strip, the desktop's own B4 read; it draws
the market's calendar only -- macro events, the companies reporting, the next OpEx -- and never
the book: no "book" event, no "yours" chip, and the remaining chips in alphabetical order (the
strip ranks held names first); the FOMC decision leads in amber, otherwise the first report in
white; ten columns, one per session; a 401 says "sign in", a failed read says NO DATA; a
degraded macro calendar says so rather than "nothing scheduled"; Home shows the first two
sessions with a report; the read happens at most every ten minutes; no text under 12px.

Run:  python tests/test_r1566_phone_next.py
The payloads are made-up rows in the route's own shape (2026-12-04); nothing about the book.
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
ISO = ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11',
       '2026-12-14', '2026-12-15', '2026-12-16', '2026-12-17', '2026-12-18']
DOW = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'MON', 'TUE', 'WED', 'THU', 'FRI']


def day(i, events=(), earn=0, chips=(), more=0):
    return {'dow': DOW[i], 'dd': ISO[i][-2:], 'iso': ISO[i], 'events': list(events), 'earn': earn,
            'book_earn': 1 if any(c.get('yours') for c in chips) else 0, 'blackout': True,
            'earn_chips': list(chips), 'earn_more': more}


def strip(degraded=(), fomc=True, macro=True):
    days = [day(i) for i in range(10)]
    if macro:
        days[1] = day(1, [{'k': 'NFIB', 'kind': 'macro'}])
        days[3] = day(3, [{'k': 'CPI', 'kind': 'macro'}, {'k': 'QQQ spread exp', 'kind': 'book'}], earn=4,
                      chips=[{'t': 'ZZZB', 'timing': 'AMC', 'implied': 9.3, 'yours': True},
                             {'t': 'ORCL', 'timing': 'AMC', 'implied': 8.1, 'yours': False},
                             {'t': 'ADBE', 'timing': 'AMC', 'implied': None, 'yours': False}], more=1)
        if fomc:
            days[7] = day(7, [{'k': 'FOMC 2pm', 'kind': 'top'}])
    return {'title': 'Next 10 sessions', 'days': days, 'next_opex': 'NEXT OPEX 12-18 · 14d',
            'next_opex_date': '2026-12-18', 'legend': ['MACRO', 'YOUR BOOK'], 'earn_feed_empty': False,
            'reactions': [{'t': 'ZZZB', 'date': ISO[0], 'timing': 'AMC', 'reaction': 3.0, 'implied': 5.0, 'yours': True}],
            'live': True, 'degraded': list(degraded), 'as_of': NOW}


STATE = {}
ASKED = []


def route(r):
    u = r.request.url
    if '/api/event-strip' in u:
        ASKED.append(1)
        if STATE.get('status', 200) != 200:
            return r.fulfill(status=STATE['status'], content_type='application/json', body='{"detail":"x"}')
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

SCR = '#pv2 .pv2-screen[data-pv2-n="5"]'
CARDS = "() => Array.from(document.querySelectorAll('" + SCR + " .pv2-card')).map(c => c.innerText)"
DAYS = "() => Array.from(document.querySelectorAll('" + SCR + " .pv2-day')).map(r => r.innerText.replace(/\\s+/g, ' ').trim())"
HOME = "() => document.querySelector('#pv2 [data-pv2-home=\"next\"]').innerText"
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""
ALL = ("() => document.querySelector('" + SCR + "').innerText + ' ' + "
       "document.querySelector('#pv2 [data-pv2-home=\"next\"]').innerText")


def load(b, clock=False, **state):
    STATE.clear()
    STATE.update(state)
    del ASKED[:]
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

    # 1. A full strip.
    ctx, pg, errs = load(b)
    cards = pg.evaluate(CARDS)
    check('two cards: NEXT TEN SESSIONS and DAY BY DAY, no "Not wired yet"',
          len(cards) == 2 and 'NEXT TEN SESSIONS' in cards[0] and 'DAY BY DAY' in cards[1]
          and not any('Not wired yet' in c for c in cards), cards)
    check('the FOMC decision leads, with its day and how far away',
          'FOMC 2pm' in cards[0] and 'Wed 12/16' in cards[0] and 'The Fed decides, 7 sessions away.' in cards[0], cards[0])
    big = pg.evaluate("() => getComputedStyle(document.querySelector('" + SCR + " .pv2-card .pv2-word')).color")
    check('the FOMC word in amber', big == 'rgb(245, 165, 36)', big)
    check('the next OpEx as a chip', 'OpEx Fri 12/18' in cards[0], cards[0])
    cols = pg.evaluate("() => document.querySelectorAll('" + SCR + " .pv2-ten-col').length")
    check('ten columns, one per session', cols == 10, cols)
    dots = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-ten-col')).map(c => c.querySelectorAll('.pv2-ten-dots i').length)")
    check('one dot per market event; the book expiry has none', dots == [0, 1, 0, 1, 0, 0, 0, 1, 0, 0], dots)
    bars = pg.evaluate("() => Array.from(document.querySelectorAll('" + SCR + " .pv2-ten-bar b')).map(b => b.style.height)")
    check('the reporting bar is full on the busiest day only', bars[3] == '100%' and all(h == '0%' for i, h in enumerate(bars) if i != 3), bars)
    rows = pg.evaluate(DAYS)
    check('ten day rows', len(rows) == 10, rows)
    check('a report day: the event, the count, the chips in alphabetical order',
          rows[3] == 'Thu 12/10 CPI 4 reporting: ADBE AMC, ORCL AMC ±8.1%', rows[3])
    check('a quiet day says so', rows[0] == 'Mon 12/7 nothing scheduled', rows[0])
    text = pg.evaluate(ALL)
    check('nothing of the book: no expiry, no held chip, no "yours", no reactions',
          'exp' not in text and 'ZZZB' not in text and 'YOUR' not in text.upper(), [l for l in text.splitlines() if 'exp' in l or 'ZZZB' in l or 'YOUR' in l.upper()])
    home = pg.evaluate(HOME)
    check('Home: the first two sessions with a report, and the OpEx',
          home.replace('\n', ' ') == 'Tue 12/8 NFIB Thu 12/10 CPI OpEx Fri 12/18', home)
    check('the Next screen and Home: no "Not wired yet"', 'Not wired yet' not in pg.evaluate(ALL))
    check('no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    check('full: no page errors', not errs, errs)
    ctx.close()

    # 2. No FOMC: the first report leads, in white.
    ctx, pg, errs = load(b, strip=strip(fomc=False))
    c0 = pg.evaluate(CARDS)[0]
    big = pg.evaluate("() => getComputedStyle(document.querySelector('" + SCR + " .pv2-card .pv2-word')).color")
    check('no FOMC: the first report leads, in white', 'NFIB' in c0 and 'The next report, 1 session away.' in c0
          and big == 'rgb(226, 232, 240)', [c0, big])
    ctx.close()

    # 3. The macro calendar failed on the server: said, not "nothing scheduled" as if quiet.
    ctx, pg, errs = load(b, strip=strip(degraded=['economic calendar: TimeoutError', 'book expiries: X'], macro=False))
    c0 = pg.evaluate(CARDS)[0]
    home = pg.evaluate(HOME)
    check('macro calendar down: the card and Home say so', 'The macro calendar did not answer.' in c0
          and 'The macro calendar did not answer.' in home, [c0, home])
    check('the book source failing is not shown', 'book' not in pg.evaluate(ALL).lower())
    ctx.close()

    # 4. Signed out: sign in, on the screen and on Home.
    ctx, pg, errs = load(b, status=401)
    cards = pg.evaluate(CARDS)
    home = pg.evaluate(HOME)
    check('401: the screen asks to sign in', len(cards) == 1 and 'This needs you signed in' in cards[0], cards)
    check('401: Home asks to sign in', 'Sign in' in home, home)
    ctx.close()

    # 5. A failed read: NO DATA.
    ctx, pg, errs = load(b, status=500)
    cards = pg.evaluate(CARDS)
    check('500: NO DATA on the screen and on Home', len(cards) == 1 and 'NO DATA' in cards[0] and 'NO DATA' in pg.evaluate(HOME), cards)
    check('failed: no page errors', not errs, errs)
    ctx.close()

    # 6. At most every ten minutes.
    ctx, pg, errs = load(b, clock=True)
    first = len(ASKED)
    pg.clock.run_for('08:00')
    pg.wait_for_timeout(500)
    mid = len(ASKED)
    pg.clock.run_for('02:30')
    pg.wait_for_timeout(1000)
    # At load the desktop's own B4 tile reads the same route once (v2.js loadAgoraMocks), so the
    # phone's reads are counted from there: none in the next eight minutes, one by ten and a half.
    check('read at load, not again within ten minutes, once more after', first in (1, 2) and mid == first
          and len(ASKED) == first + 1, [first, mid, len(ASKED)])
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

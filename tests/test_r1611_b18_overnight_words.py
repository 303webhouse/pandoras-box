"""R-IV.1611(c)5 / (k) -- build 18: the pages' words for the overnight session, at night.

Run:  python tests/test_r1611_b18_overnight_words.py

EVERY FIXTURE IS INVENTED (the repo is public). The browser clock is SET, never waited for:
02:14 ET Thu 2026-12-10 is inside the overnight session that leads into Thursday.
Widths: 1280 (desktop) and 375 (phone).
"""
import io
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


JS = io.open(os.path.join(ROOT, 'v2.js'), encoding='utf-8').read()

# ── static: the River's phrase and the tag words ─────────────────────────────────────────
check('SESSION_PHRASE has overnight -> "in the overnight session"',
      "overnight: 'in the overnight session'" in JS)
check('the tile tag word for overnight is OVERNIGHT, never CLOSED',
      "overnight: 'OVERNIGHT'" in JS)
check('no chip time is drawn on a UTC clock any more',
      ".toISOString().slice(11, 16) + 'Z'" not in JS)

NIGHT = datetime(2026, 12, 10, 7, 14, tzinfo=timezone.utc)      # 02:14 ET, overnight
NIGHT_ISO = '2026-12-10T07:10:00Z'
MORNING = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)    # 10:00 ET, regular
STATE = {}


def strip(session):
    vals = {'SPY': -0.4, 'QQQ': -0.5, 'IWM': 0.3, 'DIA': 0.1, 'RSP': 0.2, 'SMH': -1.0}
    return {'indices': [{'symbol': s, 'kind': 'index', 'value': v, 'as_of': '2026-12-09T21:00:00Z'} for s, v in vals.items()],
            'incoherent': [], 'as_of': '2026-12-09T21:00:00Z', 'data_age_seconds': 36000, 'degraded': False,
            'flatline': False, 'market_session': session, 'session': 'open' if session == 'regular' else 'closed'}


def route(r):
    u = r.request.url
    s = STATE['session']

    def j(o, code=200):
        r.fulfill(status=code, content_type='application/json', body=json.dumps(o))
    if '/api/stable/index-strip' in u:
        return j(strip(s))
    if '/api/stable/futures' in u:
        return j({'futures': [], 'etfs': [], 'market_session': s, 'session': 'closed', 'as_of': NIGHT_ISO})
    if '/api/board/tide' in u:
        return j({'tide': None, 'as_of': None, 'data_age_seconds': None, 'degraded': False,
                  'market_session': s, 'session': 'open' if s == 'regular' else 'closed'})
    if '/api/yield-curve' in u:
        return j({'as_of': '2026-12-09', 'spreads': {'2s10s': 0.5}, 'shape': {'word': 'NORMAL', 'basis': 'synthetic'},
                  'heads': [], 'rows': []})
    if '/api/stable/movers' in u:
        return j({'gainers': [], 'losers': [], 'as_of': '2026-12-09T20:55:00Z', 'data_age_seconds': 36000,
                  'degraded': False, 'flatline': False, 'session': 'closed', 'market_session': s})
    if '/api/trade-ideas/notices' in u:
        return j({'notices': []})
    if '/api/trade-ideas' in u:
        return j({'signals': STATE.get('signals', []), 'total': len(STATE.get('signals', []))})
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


TAGS = "() => Array.from(document.querySelectorAll('.closed-tag')).map(t => [t.textContent, t.title])"
CHIPS = "() => Array.from(document.querySelectorAll('.vintage-chip')).map(c => c.textContent + ' | ' + (c.title || ''))"
UTC_CLOCK = re.compile(r'\b\d{2}:\d{2}Z\b')

with sync_playwright() as p:
    b = p.chromium.launch()

    # ── 1280, 02:14 ET: overnight ──────────────────────────────────────────────────────────
    ctx, pg, errs = load(b, 1280, 900, NIGHT, session='overnight')
    tags = pg.evaluate(TAGS)
    check('1280 night: the closed-session tiles carry a tag', len(tags) >= 1, tags)
    check('1280 night: every tag says OVERNIGHT, none says CLOSED', tags and all(t[0] == 'OVERNIGHT' for t in tags), tags)
    check('1280 night: every tag explains "Regular session closed" and "Options closed · reopen 9:30 ET"',
          tags and all('Regular session closed' in t[1] and 'Options closed · reopen 9:30 ET' in t[1] for t in tags), tags)
    # textContent, not innerText: the tide's second line sits inside its collapsed details.
    body = pg.evaluate("() => document.body.textContent")
    check('1280 night: the tide says Options closed · reopen 9:30 ET', 'Options closed · reopen 9:30 ET' in body, body[:600])
    check('1280 night: no "market closed · flow resumes" wording anywhere', 'flow resumes at the open' not in body.lower())
    flag = pg.evaluate("() => (document.getElementById('ycFlag') || {}).textContent || ''")
    check('1280 night: the yield curve says Regular session closed, not CLOSED',
          flag.startswith('Regular session closed') and 'FRED as of 2026-12-09' in flag, flag)
    chips = pg.evaluate(CHIPS)
    check('1280 night: no chip shows a UTC clock', not any(UTC_CLOCK.search(c) for c in chips), chips)
    check('1280 night: no page error', not errs, errs)
    ctx.close()

    # ── 1280, 10:00 ET: a swing signal that fired overnight, released at the open ─────────
    sig = {'signal_id': 'SYN-1', 'ticker': 'SPY', 'signal_type': 'GOLDEN_TOUCH', 'direction': 'LONG',
           'timeframe': 'D', 'fired_at': '2026-12-10T07:14:00Z', 'timestamp': '2026-12-10T07:14:00Z',
           'created_at': '2026-12-10T07:14:00Z', 'release_at': '2026-12-10T14:30:00Z', 'session': 'overnight',
           'status': 'ACTIVE', 'entry_price': 100.0}
    ctx, pg, errs = load(b, 1280, 900, MORNING, session='regular', signals=[sig])
    held = pg.evaluate("() => Array.from(document.querySelectorAll('.rv-held, .rl-held')).map(e => e.textContent)")
    check('1280 morning: the held signal reads "in the overnight session"',
          held and all('in the overnight session' in h for h in held), held)
    check('1280 morning: nothing says "while the market was closed" for it',
          not any('while the market was closed' in h for h in held), held)
    tags = pg.evaluate(TAGS)
    check('1280 morning: no closed tags in the regular session', tags == [], tags)
    ctx.close()

    # ── 375, 02:14 ET: the phone ───────────────────────────────────────────────────────────
    ctx, pg, errs = load(b, 375, 812, NIGHT, session='overnight')
    txt = pg.evaluate("() => (document.getElementById('pv2') || document.body).innerText")
    check('375 night: the phone says Regular session closed', 'Regular session closed' in txt, txt[:600])
    check('375 night: the phone never says "Market closed"', 'market closed' not in txt.lower(), txt[:600])
    check('375 night: no UTC clock on the phone', not UTC_CLOCK.search(txt), txt[:600])
    check('375 night: no page error', not errs, errs)
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

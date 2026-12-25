"""R-IV.1611(f) -- build 21: the Book says when the loss alert cannot see (built on build 19's fixture).

Run:  python tests/test_r1611_b21_loss_alert_line.py

EVERY FIXTURE IS MADE UP (the repo is public): accounts, tickers, quantities, prices and P&L are
invented. The browser clock is SET to 02:14 ET Thu 2026-12-10 (inside the overnight session), never
waited for. Widths: 1280 (desktop) and 375 (phone).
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
check('the page never works the session out itself: it reads mark_session / mark_before_last_close',
      "r.mark_before_last_close === true" in JS and 'r.mark_session ||' in JS)

NIGHT = datetime(2026, 12, 10, 7, 14, tzinfo=timezone.utc)

BAL = [
    {'account_name': 'ACCT_A', 'account_display': 'Account A', 'balance': 5000.0, 'balance_partial': False,
     'balance_cash': 1000.0, 'balance_positions_counted': 9, 'balance_positions_unvalued': [], 'in_scope': True,
     'cash_anchor': {'as_of': '2026-09-24', 'as_of_is_instant': False}},
    {'account_name': 'ACCT_B', 'account_display': 'Account B', 'balance': 3000.0, 'balance_partial': False,
     'balance_cash': 2000.0, 'balance_positions_counted': 1, 'balance_positions_unvalued': [], 'in_scope': True,
     'cash_anchor': {'as_of': '2026-09-24', 'as_of_is_instant': False}},
]



def row(i, tkr, mark, at, session, run, before, pnl=5.0):
    return {'id': 700 + i, 'position_id': 'POS_%d' % i, 'ticker': tkr, 'account': 'ACCT_A',
            'account_display': 'Account A', 'asset_type': 'EQUITY', 'structure': 'stock', 'status': 'OPEN',
            'expiry': None, 'dte': None, 'direction': 'LONG', 'entry_price': 100.0, 'entry_date': '2026-10-01',
            'open_quantity': 3, 'open_quantity_basis': 'lots', 'quantity': 3, 'cost_basis': 300.0,
            'current_price': mark, 'unrealized_pnl': pnl, 'mark_status': 'OK', 'mark_reason': None,
            'price_updated_at': at, 'mark_checked_at': at, 'provenance': 'IMPORTED',
            'long_strike': None, 'short_strike': None, 'strategy_tag': None, 'tags': [], 'derived': {},
            'mark_session': session, 'mark_session_date': '2026-12-09', 'mark_run': run,
            'mark_before_last_close': before}


OPEN = [
    # the 16:47 ET post-close run: current, labelled with its run
    row(1, 'VTI', 101.0, '2026-12-09T21:47:00Z', 'after_hours', 'post-close', False),
    # a mark from 14:02 ET, before Wednesday's close: drawn with its own time and session
    row(2, 'XLU', 82.0, '2026-12-09T19:02:00Z', 'regular', None, True),
]
WORDS = ("Loss alert paused since the last mark, Wed 12/9 4:47 PM ET · resumes at the next session's "
         "first mark, Thu 12/10 9:02 AM ET · T2 still reads the official close")
VISION = {'state': 'paused', 'words': WORDS, 'last_mark_at': '2026-12-09T21:47:00Z',
          'resumes_at': '2026-12-10T09:02:00-05:00', 't2': 'T2 still reads the official close'}
PNL = {'daily': {'dollar': 12.5, 'pct': 0.2, 'compare_date': '2026-12-08', 'session_date': '2026-12-09',
                 'session_finished': True, 'session_label': 'Wed 12/9 close'}}
GREEKS = {'status': 'ok', 'totals': {'delta': 1.0, 'gamma': 0.0, 'theta': -1.0, 'vega': 0.5},
          'coverage': {'legs_expected': 2, 'legs_priced': 2, 'complete': True, 'per_greek': {}},
          'computed_at': '2026-12-10T07:10:00Z', 'as_of': '2026-12-09T21:00:00Z',
          'as_of_basis': 'the chain as of the 2026-12-09 regular close; options do not trade outside the regular session'}


def route(r):
    u = r.request.url

    def j(o, s=200):
        r.fulfill(status=s, content_type='application/json', body=json.dumps(o))

    if '/api/portfolio/balances' in u:
        return j(BAL)
    if '/api/portfolio/cash-balance' in u:
        return j({'accounts': {}})
    if '/api/portfolio/pnl' in u:
        return j(PNL)
    if '/api/portfolio/loss-alert/status' in u:
        return j(VISION)
    if '/api/chronos/next-earnings-batch' in u:
        return j({'earnings': {}})
    if re.search(r'/api/v2/positions/POS_\d+/lots', u):
        return j({'lots': [], 'agrees_with_stored': True, 'derived': {'qty': 0}, 'stored_quantity': 0})
    if re.search(r'/api/v2/positions/POS_\d+/legs', u):
        return j({'legs': []})
    if '/api/v2/positions/greeks' in u:
        return j(GREEKS)
    if '/api/v2/positions' in u:
        if 'status=OPEN' in u:
            return j({'positions': OPEN, 'count': len(OPEN), 'cache_age_seconds': 5,
                      'last_close_at': '2026-12-09T21:00:00Z'})
        return j({'positions': [], 'count': 0})
    return j({}, 404)


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        return os.path.join(ROOT, p.split('?')[0].lstrip('/') or 'v2.html')


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]


def page(b, w, h, q=''):
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
    ctx.clock.set_fixed_time(NIGHT)
    pg = ctx.new_page()
    errs = []

    def own(e):
        st = getattr(e, 'stack', '') or ''
        if 'tradingview' in st.lower() and '127.0.0.1' not in st:
            return
        errs.append('pageerror: ' + str(e))
    pg.on('pageerror', own)
    pg.route('**/api/**', route)
    pg.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg.goto(BASE + 'v2.html' + q + ('&' if q else '?') + 'wide=old', wait_until='domcontentloaded')
    pg.wait_for_timeout(2800)
    return pg, ctx, errs


ALLTEXT = """() => document.body.textContent + ' || ' + [...document.querySelectorAll('[title]')].map((e) => e.title).join(' || ')"""
LINES = """() => [...document.querySelectorAll('.pq-body [data-pq-line], .pq-body [data-pq-row]')]
  .filter((e) => e.getBoundingClientRect().height > 0).map((e) => (e.innerText || '').replace(/\\s+/g, ' ').trim())"""

LOSS = """() => [...document.querySelectorAll('.loss-line')].filter(e => e.getBoundingClientRect().height > 0)
  .map(e => ({ t: e.textContent, s: e.dataset.loss, c: getComputedStyle(e).color }))"""

AMBER = """() => { const t = document.createElement('span'); t.style.color = 'var(--amber)'; document.body.appendChild(t);
  const c = getComputedStyle(t).color; t.remove(); return c; }"""

with sync_playwright() as p:
    b = p.chromium.launch()
    for w, h, tag, q in ((1280, 900, '1280', ''), (375, 812, '375', '?phone=classic'), (1280, 900, '1280 ?clean=off', '?clean=off')):
        pg, ctx, errs = page(b, w, h, q)
        ll = pg.evaluate(LOSS)
        check(tag + ' night: the Book draws the loss alert pause in the server words', len(ll) == 1 and ll[0]['t'] == WORDS, ll)
        check(tag + ' night: the paused line is the theme amber exactly',
              ll and ll[0]['s'] == 'paused' and ll[0]['c'] == pg.evaluate(AMBER), (ll, pg.evaluate(AMBER)))
        check(tag + ' night: no page error', not errs, errs)
        ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

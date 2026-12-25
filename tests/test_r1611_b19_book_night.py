"""R-IV.1611(d) -- build 19: the Book tells the truth at night.

Run:  python tests/test_r1611_b19_book_night.py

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

with sync_playwright() as p:
    b = p.chromium.launch()
    for w, h, tag in ((1280, 900, '1280'), (375, 812, '375')):
        pg, ctx, errs = page(b, w, h, '?phone=classic' if w < 769 else '')  # build 32 (R-IV.1635(f)1): the covered desktop starts only on the classic page at phone width
        tile = pg.evaluate("() => { const e = document.getElementById('bookBody') || document.querySelector('[gs-id=book]') || document.body; return e.textContent; }")
        check(tag + ' night: the Book tile labels Day P&L with its session, "Day P&L · Wed 12/9 close"',
              'Day P&L \u00b7 Wed 12/9 close' in tile, tile[:500])
        allt = pg.evaluate(ALLTEXT)
        check(tag + ' night: the greeks say the chain\'s time, "Greeks as of Wed 12/9 4:00 PM ET"',
              'Greeks as of Wed 12/9 4:00 PM ET' in allt and 'Greeks computed Thu 12/10 2:10 AM ET' in allt,
              re.findall(r'Greeks [^|]{0,120}', allt))
        pg.evaluate("() => { const b = document.getElementById('bookPanelBtn'); if (b) b.click(); }")
        try:
            pg.wait_for_selector('.pp-panel.open', timeout=8000)
        except Exception:
            pass
        pg.wait_for_timeout(900)
        lines = pg.evaluate(LINES)
        amber = pg.evaluate("""() => [...document.querySelectorAll('.pq-body [data-pq-line], .pq-body [data-pq-row]')]
          .filter((e) => e.getBoundingClientRect().height > 0 && /XLU/.test(e.innerText || ''))
          .map((e) => !!e.querySelector('.pq-age.amb, .pq-amb'))""")
        check(tag + ' night: that mark is not drawn as verified (its age is amber)', amber == [True], amber)
        xlu = [l for l in lines if 'XLU' in l]
        vti = [l for l in lines if 'VTI' in l]
        check(tag + ' night: a mark from before the close is drawn with its own time and session',
              len(xlu) == 1 and 'mark 2:02 PM ET \u00b7 Wed 12/9 regular session' in xlu[0], lines)
        check(tag + ' night: the 16:47 mark is labelled as the post-close run',
              len(vti) == 1 and 'post-close run' in vti[0], lines)
        # The AT A GLANCE Day P&L card; on a narrow screen the glance is a strip, opened first.
        card = pg.evaluate("() => (document.querySelector('.pq-day .pq-ct') || {}).textContent || ''")
        if not card:
            pg.evaluate("() => { const g = document.querySelector('[data-pq-glance]'); if (g) g.click(); }")
            pg.wait_for_timeout(500)
            card = pg.evaluate("() => (document.querySelector('.pq-day .pq-ct') || {}).textContent || ''")
        check(tag + ' night: the panel\'s Day P&L card carries the session label',
              card == 'Day P&L · Wed 12/9 close', card)
        check(tag + ' night: no page error', not errs, errs)
        ctx.close()
    # The rollback layout (?clean=off) draws the older Book tile; it carries the label too.
    pg, ctx, errs = page(b, 1280, 900, '?clean=off')
    body = pg.evaluate("() => document.body.textContent")
    check('1280 night, ?clean=off: the older Book tile says "Day P&L · Wed 12/9 close"',
          'Day P&L · Wed 12/9 close' in body, body[:300])
    check('1280 night, ?clean=off: no page error', not errs, errs)
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

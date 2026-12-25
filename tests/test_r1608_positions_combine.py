"""R-IV.1608(e) -- the Positions panel draws several buys of one instrument in one account as ONE line.

Run:  python tests/test_r1608_positions_combine.py

EVERY FIXTURE HERE IS MADE UP (R-IV.1608(f)): accounts, tickers' quantities, prices, costs, dates
and buckets are invented. No real book figure, account number or plan wording appears.
Widths: 1280 (desktop) and 375 (phone), the two R-IV.1608(g) names.
"""
import io
import json
import os
import re
import sys
import threading
import http.server
import socketserver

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


JS = io.open(os.path.join(ROOT, 'v2.js'), encoding='utf-8').read()
HTML = io.open(os.path.join(ROOT, 'v2.html'), encoding='utf-8').read()
CSS = io.open(os.path.join(ROOT, 'assets', 'positions-clean.css'), encoding='utf-8').read()
css_code = re.sub(r'/\*.*?\*/', '', CSS, flags=re.S)
check('positions-clean.css still carries no hex literal', not re.findall(r'#[0-9a-fA-F]{3,8}\b', css_code))
check('the combine is display only: pqLines is built from BK.open.rows and writes nothing back',
      'function pqLines(rows)' in JS and not re.search(r'BK\.open\.rows\s*=\s*pqLines', JS))

BAL = [
    {'account_name': 'ACCT_A', 'account_display': 'Account A', 'balance': 5000.0, 'balance_partial': False,
     'balance_cash': 1000.0, 'balance_positions_counted': 9, 'balance_positions_unvalued': [], 'in_scope': True,
     'cash_anchor': {'as_of': '2026-09-24', 'as_of_is_instant': False}},
    {'account_name': 'ACCT_B', 'account_display': 'Account B', 'balance': 3000.0, 'balance_partial': False,
     'balance_cash': 2000.0, 'balance_positions_counted': 1, 'balance_positions_unvalued': [], 'in_scope': True,
     'cash_anchor': {'as_of': '2026-09-24', 'as_of_is_instant': False}},
]


def row(i, acct, tkr, qty, entry, pnl, *, struct='stock', asset='EQUITY', expiry=None, dte=None, strikes=(None, None),
        mark=105.0, prov='IMPORTED', bucket=None, opened='2026-10-01', status='OK', at='2026-10-24T20:00:00Z', side='LONG'):
    cost = None if (entry is None or qty is None) else round(entry * qty * (100 if asset == 'OPTION' else 1), 2)
    return {'id': 900 + i, 'position_id': 'POS_%d' % i, 'ticker': tkr, 'account': acct,
            'account_display': {'ACCT_A': 'Account A', 'ACCT_B': 'Account B'}[acct],
            'asset_type': asset, 'structure': struct, 'status': 'OPEN', 'expiry': expiry, 'dte': dte,
            'direction': side, 'entry_price': entry, 'entry_date': opened,
            'open_quantity': qty, 'open_quantity_basis': 'lots' if qty is not None else 'unknown: no lots',
            'quantity': qty, 'cost_basis': cost, 'current_price': mark, 'unrealized_pnl': pnl,
            'mark_status': status if mark is not None else None, 'mark_reason': 'made-up reason',
            'price_updated_at': at if mark is not None else None, 'mark_checked_at': at, 'provenance': prov,
            'long_strike': strikes[0], 'short_strike': strikes[1], 'strategy_tag': bucket, 'tags': [], 'derived': {}}


OPEN = [
    # (g)1: three buys of one ticker in one account -> one line, 10 shares, avg (180+300+530)/10 = 101.00.
    row(1, 'ACCT_A', 'VTI', 2, 90.0, 30.0, bucket='B1', opened='2026-09-02', at='2026-10-24T18:00:00Z'),
    row(2, 'ACCT_A', 'VTI', 3, 100.0, 15.0, bucket='B2', opened='2026-09-15', prov='SCREEN_VERIFIED', status='STALE'),
    row(3, 'ACCT_A', 'VTI', 5, 106.0, -5.0, opened='2026-10-01'),
    # (g)2: the same ticker in a second account stays its own line, drawn exactly as today.
    row(4, 'ACCT_B', 'VTI', 4, 95.0, 40.0),
    # (g)3: a piece with no P&L -> the line's P&L is "—".
    row(5, 'ACCT_A', 'XLU', 6, 80.0, 12.0, mark=82.0),
    row(6, 'ACCT_A', 'XLU', 4, 81.0, None, mark=82.0),
    # (g)3: a piece with no entry price -> "avg —".
    row(7, 'ACCT_A', 'SCHD', 10, 27.0, 5.0, mark=27.5),
    row(8, 'ACCT_A', 'SCHD', 5, None, 2.0, mark=27.5),
    # (g)5: identical options combine; a different expiry does not.
    row(9, 'ACCT_A', 'SPY', 1, 4.0, 50.0, struct='long_put', asset='OPTION', expiry='2026-12-18', dte=11, strikes=(500, None), mark=4.5),
    row(10, 'ACCT_A', 'SPY', 2, 5.5, -20.0, struct='long_put', asset='OPTION', expiry='2026-12-18', dte=11, strikes=(500, None), mark=4.5),
    row(11, 'ACCT_A', 'SPY', 1, 7.0, 10.0, struct='long_put', asset='OPTION', expiry='2027-01-15', dte=39, strikes=(500, None), mark=7.1),
]
ROWS_BY_ID = {r['id']: r for r in OPEN}


def route(r):
    u = r.request.url

    def j(o, s=200):
        r.fulfill(status=s, content_type='application/json', body=json.dumps(o))

    if '/api/portfolio/balances' in u:
        return j(BAL)
    if '/api/portfolio/cash-balance' in u:
        return j({'accounts': {}})
    if '/api/portfolio/pnl' in u:
        return j({'daily': {'dollar': None}})
    if '/api/chronos/next-earnings-batch' in u:
        return j({'earnings': {}})
    if re.search(r'/api/v2/positions/POS_\d+/lots', u):
        return j({'lots': [], 'agrees_with_stored': True, 'derived': {'qty': 0}, 'stored_quantity': 0})
    if re.search(r'/api/v2/positions/POS_\d+/legs', u):
        return j({'legs': []})
    if '/api/v2/positions/greeks' in u:
        return j({'status': 'ok', 'totals': {}, 'coverage': None})
    if '/api/v2/positions' in u:
        if 'status=OPEN' in u:
            return j({'positions': OPEN, 'count': len(OPEN), 'cache_age_seconds': 5})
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
SHOTDIR = os.environ.get('SHOTDIR')


def page(b, w, h):
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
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
    pg.goto(BASE + 'v2.html?wide=old', wait_until='domcontentloaded')
    pg.wait_for_timeout(2600)
    return pg, ctx, errs


def open_panel(pg):
    pg.evaluate("() => { const b = document.getElementById('bookPanelBtn'); if (b) b.click(); }")
    pg.wait_for_selector('.pp-panel.open', timeout=8000)
    pg.wait_for_timeout(900)


def shot(pg, name):
    if SHOTDIR:
        os.makedirs(SHOTDIR, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTDIR, name + '.png'))


# What is drawn: every line (combined or single) and every unfolded piece, in order, as text.
READ = """() => { const t = (e) => (e.innerText || '').replace(/\\s+/g, ' ').trim();
  const items = [...document.querySelectorAll('.pq-body [data-pq-line], .pq-body [data-pq-row]')].filter((e) => e.getBoundingClientRect().height > 0);
  return { items: items.map((e) => ({ line: e.hasAttribute('data-pq-line'), piece: e.classList.contains('pq-piece'), id: e.dataset.id || null,
      key: e.dataset.pqLine || null, text: t(e), exp: e.getAttribute('aria-expanded'),
      cells: e.cells ? [...e.cells].map((c) => t(c)) : null,
      ageAmber: !!e.querySelector('.pq-age.amb, .pq-amb'),
      dot: (e.querySelector('.pq-dot') || {}).getAttribute ? e.querySelector('.pq-dot').getAttribute('data-state') : null,
      indent: (() => { const c = e.cells ? e.cells[0] : e; return parseFloat(getComputedStyle(c).paddingLeft); })() })),
    groups: [...document.querySelectorAll('.pq-gbtn')].map(t),
    tabs: [...document.querySelectorAll('.pq-tabs [role=tab]')].map(t),
    accts: [...document.querySelectorAll('.pq-acct')].map(t),
    hash: location.hash, pick: !!document.querySelector('.pq-pick, .pq-sheet') }; }"""


def run(b, w, h, tag):
    pg, ctx, errs = page(b, w, h)
    open_panel(pg)
    d = pg.evaluate(READ)
    items = d['items']
    lines = [x for x in items if not x['piece']]
    combined = [x for x in items if x['line']]
    say('%s: %d drawn: %s' % (tag, len(items), ' | '.join(x['text'][:60] for x in items)))
    check(tag + ': folded is the default -- no piece is drawn', not any(x['piece'] for x in items), items)

    def find(tk, acct_line=True, contains=''):
        return [x for x in lines if re.search(r'(^|\s)' + tk + r'(\s|$|×)', x['text']) and contains in x['text']]

    # (g)1
    vti = [x for x in combined if x['key'].startswith('ACCT_A|VTI|S|')]
    check(tag + ': (g)1 three VTI buys in one account draw as ONE line', len(vti) == 1, [x['text'] for x in combined])
    if vti:
        v = vti[0]
        check(tag + ': (g)1 the line sums the quantity (10)', ('×10' in v['text']) if w < 500 else (v['cells'][2] == '10'), v)
        check(tag + ': (g)1 it reads "Shares · 3 buys · avg 101.00"', 'Shares · 3 buys · avg 101.00' in v['text'], v['text'])
        check(tag + ': (g)1 the P&L is the sum of every piece (+$40)', '+$40' in v['text'], v['text'])
        check(tag + ': the dot is the WEAKEST provenance among the pieces', v['dot'] == X_STATE['SCREEN_VERIFIED'], v['dot'])
        check(tag + ': the age is amber when any piece\'s mark is amber', v['ageAmber'], v)
    # (g)2
    bvti = [x for x in lines if x['id'] == '904']
    check(tag + ': (g)2 the same ticker in a second account stays its own line, drawn as today (no fold)',
          len(bvti) == 1 and not bvti[0]['line'] and '3 buys' not in bvti[0]['text'] and 'Shares' in bvti[0]['text'], bvti)
    # (g)3
    xlu = [x for x in combined if '|XLU|' in x['key']]
    check(tag + ': (g)3 a piece with no P&L makes the line\'s P&L "—", never a partial sum',
          len(xlu) == 1 and '+$12' not in xlu[0]['text'] and '—' in xlu[0]['text'], xlu)
    schd = [x for x in combined if '|SCHD|' in x['key']]
    check(tag + ': (g)3 a piece with no entry price makes "avg —"', len(schd) == 1 and 'avg —' in schd[0]['text'], schd)
    # (g)5
    spy = [x for x in combined if '|SPY|O|' in x['key']]
    check(tag + ': (g)5 identical options combine (1 + 2 contracts, 2 buys)', len(spy) == 1 and '2 buys' in spy[0]['text']
          and (('×3' in spy[0]['text']) if w < 500 else spy[0]['cells'][2] == '3'), spy)
    jan = [x for x in lines if x['id'] == '911']
    check(tag + ': (g)5 a different expiry stays its own line', len(jan) == 1 and not jan[0]['line'], jan)
    # (g)6
    check(tag + ': (g)6 six lines drawn from eleven rows', len(lines) == 6, len(lines))
    check(tag + ': (g)6 the OPEN tab counts lines (6)', d['tabs'] and d['tabs'][0].upper() == 'OPEN 6', d['tabs'])
    check(tag + ': (g)6 each account header counts its lines (5 and 1)',
          len(d['groups']) == 2 and '5 open' in d['groups'][0].lower() and '1 open' in d['groups'][1].lower(), d['groups'])
    if w >= 500:   # the phone strip has no third line, by design (R-IV.1382(d)10)
        check(tag + ': (g)6 the account strip counts lines', '6 open' in d['accts'][0]
              and any('5 open' in a for a in d['accts']) and any('1 open' in a for a in d['accts']), d['accts'])

    # (g)4: unfold, a piece opens the drawer, fold.
    key = vti[0]['key'] if vti else ''
    pg.click('[data-pq-line="%s"]' % key); pg.wait_for_timeout(250)
    u = pg.evaluate(READ)
    pcs = [x for x in u['items'] if x['piece']]
    check(tag + ': (g)4 tapping the line unfolds its three pieces in place, indented',
          len(pcs) == 3 and all(x['indent'] >= 30 for x in pcs) and sorted(x['id'] for x in pcs) == ['901', '902', '903'], pcs)
    ln = [x for x in u['items'] if x['key'] == key]
    check(tag + ': (g)4 the unfolded line says it is expanded', ln and ln[0]['exp'] == 'true', ln)
    p2 = [x for x in pcs if x['id'] == '902']
    check(tag + ': (g)4 each piece shows its own quantity, cost, bucket and date',
          p2 and ('×3' in p2[0]['text'] if w < 500 else p2[0]['cells'][2] == '3') and 'cost $300' in p2[0]['text']
          and 'bucket B2' in p2[0]['text'] and 'opened Sep 15' in p2[0]['text'], p2)
    check(tag + ': (g)4 each piece shows its own P&L', p2 and '+$15' in p2[0]['text'], p2)
    check(tag + ': the header count does not move when a line unfolds', u['tabs'][0].upper() == 'OPEN 6', u['tabs'])
    shot(pg, 'r1608-%d-unfolded' % w)
    pg.click('[data-pq-row][data-id="902"]'); pg.wait_for_timeout(800)
    k = pg.evaluate(READ)
    check(tag + ': (g)4 tapping a piece opens the drawer for THAT row', k['hash'] == '#positions/902' and k['pick'], (k['hash'], k['pick']))
    if w < 500:
        pg.go_back()
    else:
        pg.evaluate("() => { const b = document.querySelector('.pq-back'); if (b) b.click(); }")
    pg.wait_for_timeout(700)
    pg.click('[data-pq-line="%s"]' % key); pg.wait_for_timeout(250)
    f = pg.evaluate(READ)
    check(tag + ': (g)4 tapping the line again folds it', not any(x['piece'] for x in f['items']) and len(f['items']) == 6,
          [x['text'][:40] for x in f['items']])
    # (e)8: the account filter works on lines.
    pg.click('[data-pq-acct="ACCT_B"]'); pg.wait_for_timeout(250)
    a = pg.evaluate(READ)
    check(tag + ': the account filter keeps lines of that account only (1)', len(a['items']) == 1 and a['items'][0]['id'] == '904',
          [x['text'][:40] for x in a['items']])
    pg.click('[data-pq-acct=""]'); pg.wait_for_timeout(250)
    # Nothing is remembered: close and reopen -> folded.
    pg.click('[data-pq-line="%s"]' % key); pg.wait_for_timeout(200)
    pg.evaluate("() => { const x = document.querySelector('.pq-x'); if (x) x.click(); }"); pg.wait_for_timeout(500)
    open_panel(pg)
    r = pg.evaluate(READ)
    check(tag + ': nothing is remembered -- reopened, every line is folded', not any(x['piece'] for x in r['items']), r['items'][:3])
    shot(pg, 'r1608-%d-folded' % w)
    check(tag + ': no page error', not errs, errs)
    ctx.close()


# The dot's data-state for a provenance code, as the page's own PROV table draws it.
X_STATE = {'SCREEN_VERIFIED': 'screen'}
check("the page draws SCREEN_VERIFIED as data-state 'screen', IMPORTED as 'imported'",
      "SCREEN_VERIFIED: ['screen'" in JS and "IMPORTED: ['imported'" in JS)
check('the weakest-first rank is the ladder order',
      "const LADDER = ['UNKNOWN', 'PRINCIPAL_REPORTED', 'SCREEN_VERIFIED', 'IMPORTED', 'BROKER_VERIFIED']" in JS
      and 'UNKNOWN: 0, PRINCIPAL_REPORTED: 1, SCREEN_VERIFIED: 2, IMPORTED: 3, BROKER_VERIFIED: 4' in JS)
with sync_playwright() as p:
    b = p.chromium.launch()
    run(b, 1280, 900, 'desktop 1280')
    run(b, 375, 812, 'phone 375')

    # R-IV.1610(c): AT A GLANCE counts LINES. Expirations on the main fixture: the two Dec 18 SPY
    # buys are one line (1, not 2), Jan 15 is 1, shares are 4 lines (not 7 rows).
    def glance_text(pg, w):
        if w < 1500:
            pg.click('[data-pq-glance]'); pg.wait_for_timeout(250)
        return pg.evaluate("() => ((document.querySelector('.pq-glance') || {}).innerText || '').replace(/\\s+/g, ' ')")
    for w, h in ((1920, 1080), (375, 812)):
        pg, ctx, errs = page(b, w, h)
        open_panel(pg)
        g = glance_text(pg, w)
        check('%d: Expirations counts lines: Dec 18 one line, Jan 15 one, shares four' % w,
              re.search(r'Dec 18 · 11 days 1\b', g) and re.search(r'Jan 15 · 39 days 1\b', g)
              and re.search(r'Shares, no expiry 4\b', g), g[:400])
        ctx.close()
    # Needs a look: two unpriced buys of one instrument plus one other unpriced line = 2, not 3.
    keep = list(OPEN)
    OPEN[:] = [row(21, 'ACCT_A', 'QQQ', 2, 400.0, None, mark=None), row(22, 'ACCT_A', 'QQQ', 1, 410.0, None, mark=None),
               row(23, 'ACCT_A', 'DIA', 3, 380.0, None, mark=None), row(24, 'ACCT_A', 'XLE', 5, 90.0, 4.0, mark=91.0)]
    for w, h in ((1920, 1080), (375, 812)):
        pg, ctx, errs = page(b, w, h)
        open_panel(pg)
        strip = pg.evaluate("() => ((document.querySelector('.pq-gstrip') || {}).innerText || '').replace(/\\s+/g, ' ')")
        g = glance_text(pg, w)
        check('%d: "Needs a look" counts unpriced LINES (2), not buys (3)' % w,
              '2 Account A positions have no price' in g and '3 Account A' not in g, g[:300])
        if w < 1500:
            check('%d: the glance strip counts unpriced lines (2)' % w, '2 have no price' in strip, strip)
        check('%d: no page error (glance)' % w, not errs, errs)
        ctx.close()
    OPEN[:] = keep

    # The legend says what "avg" is.
    pg, ctx, errs = page(b, 1280, 900)
    open_panel(pg)
    pg.click('.pq-ib'); pg.wait_for_timeout(200)
    info = pg.evaluate("() => (document.querySelector('.pq-info') || {}).innerText || ''")
    check('the legend says avg is the hub\'s plain weighted average, not the broker\'s tax-lot figure',
          'plain weighted average' in info and 'not the broker’s tax-lot figure' in info, info[:200])
    ctx.close()
    b.close()

say('')
say('%d FAILED' % len(fails) if fails else 'ALL PASS')
sys.exit(1 if fails else 0)

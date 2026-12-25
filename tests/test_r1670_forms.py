"""R-IV.1670: the three forms that write to the book send the quantity as typed, and no value of their own.

Run:  python tests/test_r1670_forms.py

Every row is made up (the repo is public). The forms cut a quantity to a whole number, so 12.345 shares were
closed as 12 and an empty quantity was added as 1; and the close form sent a value worked out from the asset
type, 100 times too high on a coin. The hub works the value out from the row's structure. "Confirm add", which
adds to a position, had never sent anything: it threw on a helper of another function and said nothing. It is
not connected until its route is repaired, and says so.
"""
import http.server
import json
import os
import socketserver
import sys
import threading

from playwright.sync_api import sync_playwright

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'frontend')
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:400] if x and not c else ''))
    if not c:
        fails.append(n)


def row(**kw):
    r = dict(position_id='P1', ticker='AAA', asset_type='EQUITY', structure='stock', status='OPEN', open_quantity=12.345,
             open_quantity_basis='made up', current_price=51.2, unrealized_pnl=3.0)
    r.update(kw)
    return r


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
SENT = []
WATCH = dict(live=True, held_count=1, quiet_count=0, quiet_note='', caption='made up', pushes=[], push_rule='', footer=dict(watched=['AAA'], watched_via={}, not_watched={}, pushes_enabled=True),
             rows=[dict(id=1, time='10:45', source='YF 15m', glyph='x', glyph_lean='bear', ticker='AAA', event='LEVEL BREAK', tf='15m', detail='made up', against=True, shown_regime='CHOP', action='review stop')])


def route(r):
    if r.request.method == 'POST' and '/api/v2/positions' in r.request.url:
        SENT.append((r.request.url.split('/api/')[1], json.loads(r.request.post_data or '{}')))
        return r.fulfill(status=200, content_type='application/json', body='{}')
    if r.request.url.endswith('/api/position-watch'):
        return r.fulfill(status=200, content_type='application/json', body=json.dumps(WATCH))
    r.fulfill(status=404, content_type='application/json', body='{}')


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={'width': 1280, 'height': 900}, timezone_id='America/Denver')
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)) if 'GridStack' not in str(e) else None)
    pg.route('**/api/**', route)
    pg.goto('http://127.0.0.1:%d/v2.html?wide=old' % srv.server_address[1], wait_until='domcontentloaded')
    pg.wait_for_function('() => !!(window.__v2 && window.__v2.openCloseForm)', timeout=15000)

    def close(r, qty=None, price='52.5'):
        SENT.clear()
        pg.evaluate('(r) => window.__v2.openCloseForm(r)', r)
        pg.wait_for_selector('#c_submit')
        offered = pg.evaluate("() => [document.querySelector('#c_qty').value, document.querySelector('#c_qty').step]")
        if qty is not None:
            pg.fill('#c_qty', qty)
        pg.fill('#c_exit', price)
        pg.click('#c_submit')
        pg.wait_for_timeout(250)
        said = pg.evaluate("() => (document.querySelector('#c_msg') || {}).textContent")
        got = SENT[0][1] if SENT else None
        pg.wait_for_timeout(600)
        return offered, got, said

    offered, got, said = close(row())
    check('a fraction of a share is offered and sent as it is', offered == ['12.345', 'any'] and got and got['quantity'] == 12.345 and got['exit_price'] == 52.5, (offered, got))
    check('and no value of the page\'s own', got and 'exit_value' not in got, got)
    offered, got, said = close(row(ticker='BTC-USD', asset_type='CRYPTO', open_quantity=0.0153), price='88000')
    check('a coin closes by its fraction, with no value of the page\'s own', got and got['quantity'] == 0.0153 and 'exit_value' not in got, got)
    offered, got, said = close(row(structure='', open_quantity=4.5))
    check('a share row with no structure is still shares', offered == ['4.5', 'any'] and got and got['quantity'] == 4.5, (offered, got))
    for word in ('stock_long', 'stock_short'):                           # R-IV.1673(f): the hub's two other words for a stock
        offered, got, said = close(row(structure=word, asset_type=None, open_quantity=4.5))
        check('a row the hub calls %s is shares: its fraction is offered and sent' % word, offered == ['4.5', 'any'] and got and got['quantity'] == 4.5, (offered, got, said))
    offered, got, said = close(row(), qty='13')
    check('more than are open is refused', got is None and 'more than the 12.345' in (said or ''), (got, said))
    offered, got, said = close(row(), qty='')
    check('an empty quantity is refused', got is None and said == 'Enter how many.', (got, said))
    spread = row(asset_type='OPTION', structure='call_debit_spread', open_quantity=2, long_strike=80, short_strike=85, expiry='2027-01-15')
    offered, got, said = close(spread, qty='1.5', price='1.2')
    check('half a contract is refused', offered == ['2', '1'] and got is None and said == 'Contracts are whole numbers.', (offered, got, said))
    offered, got, said = close(spread, qty='1', price='1.2')
    check('one of two contracts is sent, with no value of the page\'s own', got and got['quantity'] == 1 and 'exit_value' not in got, got)

    def add(structure, qty):
        SENT.clear()
        pg.evaluate('() => window.__v2.openAddForm()')
        pg.wait_for_selector('#f_submit')
        pg.fill('#f_ticker', 'AAA')
        pg.evaluate("() => { const s = document.querySelector('#f_account'); s.innerHTML = '<option value=\"A1\" selected>A1</option>'; }")
        pg.select_option('#f_structure', structure)
        pg.fill('#f_qty', qty)
        pg.fill('#f_entry', '1.25')
        if structure != 'stock':
            pg.fill('#f_expiry', '01/15/2027')
            pg.fill('#f_long', '80')
            pg.fill('#f_short', '85')
        pg.click('#f_submit')
        pg.wait_for_timeout(300)
        said = pg.evaluate("() => (document.querySelector('#f_msg') || {}).textContent")
        got = SENT[0][1] if SENT else None
        pg.evaluate("() => { const c = document.querySelector('#f_cancel'); if (c) c.click(); }")
        pg.wait_for_timeout(500)
        return got, said

    got, said = add('stock', '4.75')
    check('adding shares keeps the fraction', got and got['quantity'] == 4.75 and got['asset_type'] == 'EQUITY', (got, said))
    got, said = add('stock', '')
    check('adding with no quantity is refused, and is not one share', got is None and said == 'Enter how many.', (got, said))
    got, said = add('call_debit_spread', '1.5')
    check('adding half a contract is refused', got is None and said == 'Contracts are whole numbers.', (got, said))
    got, said = add('call_debit_spread', '3')
    check('adding three contracts is three', got and got['quantity'] == 3, (got, said))

    def more(r, qty, price='51', when=None, exact=None, note=None):
        SENT.clear()
        pg.evaluate('(r) => window.__v2.openAddToPositionForm(r)', r)
        pg.wait_for_selector('#a_submit')
        step = pg.evaluate("() => document.querySelector('#a_qty').step")
        pg.fill('#a_qty', qty)
        pg.fill('#a_price', price)
        for sel, v in (('#a_when', when), ('#a_cost', exact), ('#a_note', note)):
            if v is not None:
                pg.fill(sel, v)
        off = pg.evaluate("() => document.querySelector('#a_submit').disabled")
        if not off:
            pg.click('#a_submit')
            pg.wait_for_timeout(300)
        said = pg.evaluate("() => [(document.querySelector('#a_msg') || {}).textContent, (document.querySelector('#a_preview') || {}).textContent]")
        got = SENT[0] if SENT else (None, None)
        pg.evaluate("() => { const c = document.querySelector('#a_cancel'); if (c) c.click(); }")
        pg.wait_for_timeout(600)
        return step, got[0], got[1], said

    held = row(open_quantity=10, cost_basis=500.0, account_display='A1')
    step, url, got, said = more(held, '2.5', when='12/18/2026', note='made up')
    check('Confirm add sends nothing, and says that nothing was saved', step == 'any' and got is None and (said[0] or '').startswith('Nothing was saved.'), (step, url, got, said))
    step, url, got, said = more(dict(held, structure='stock_long', asset_type=None), '2.5', price='51')
    check('adding to a row the hub calls stock_long is counted per share, not per hundred', step == 'any' and '127.50' in (said[1] or '') and '12,750' not in (said[1] or ''), (step, said))
    step, url, got, said = more(dict(spread, cost_basis=240.0), '1.5', price='1.2')
    check('half a contract cannot be confirmed', step == '1' and got is None and said[1] == 'Contracts are whole numbers.', (step, got, said))
    check('no page error in any of the forms', not errs, errs)

    # the desktop's Position Watch panel: its read threw on the same kind of missing name, and it never drew a row
    pg.evaluate("() => { const b = document.createElement('button'); b.id = 'posWatchBtn'; if (!document.querySelector('#posWatchBtn')) document.body.appendChild(b); document.querySelector('#posWatchBtn').click(); }")
    pg.wait_for_selector('.pw-panel.open', timeout=6000)
    said = pg.evaluate("() => document.querySelector('.pw-panel').innerText.replace(/\\s+/g, ' ')")
    check('Position Watch draws the alerts it is sent', 'AAA' in said and 'AGAINST YOU' in said and 'HELD' in said, said[:300])
    pg.click('.pw-panel .pw-x')
    pg.wait_for_timeout(500)
    WATCH['rows'].append(dict(WATCH['rows'][0], id=2, ticker='BBB'))
    pg.evaluate("() => document.querySelector('#posWatchBtn').click()")
    pg.wait_for_selector('.pw-panel.open', timeout=6000)
    check('and reads them again at the next opening', 'BBB' in pg.evaluate("() => document.querySelector('.pw-panel').innerText"))
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

"""R-IV.1662: BOOK in the new look, at 360 x 740 (drawing: rulings/phone-r2/book).

Run:  python tests/test_r1662_phone_book.py

EVERY POSITION AND FIGURE IS MADE UP (the repo is public). BOOK is served to a signed-in reader only;
here the answers are stubs. ?book=old keeps the older panel under the BOOK button (R-IV.1667).
"""
import copy
import http.server
import json
import os
import socketserver
import sys
import threading
import time

from playwright.sync_api import sync_playwright

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'frontend')
LIME, RED, TEAL, GREY, WHITE, AMBER = '#7CFF6B', '#ff5c33', '#14b8a6', '#8b98ad', '#e2e8f0', '#f5a524'
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:500] if x and not c else ''))
    if not c:
        fails.append(n)


def rgb(h):
    return 'rgb(%d, %d, %d)' % tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


# ── made-up answers, in the shape of /api/phone/book ──
def option(ticker, what, held, expiry, days, pnl, pct, reach, **kw):
    one = dict(now=78.9, day_pct=1.3, usual_day_pct=1.4, max_gain=1310.0, max_loss=190.0, gain_open=False, loss_open=False,
               made_pct=9, break_even=80.63, needs_pct=2.2, range=[75.0, 82.8], line=[[72, -190], [80, -190], [85, 1310], [90, 1310]],
               stock1=82.0, day1=-7.2, vol1=9.1, spy1=14.0)
    one.update(kw.pop('one', {}))
    l = dict(id='%s|%s' % (ticker, what), account='A1', ticker=ticker, kind='option', what=what, held=held, expiry=expiry, days=days,
             soon=days <= 7, pnl=pnl, pnl_pct=pct, reach=reach, late=False, mark_at='2026-12-23T18:02:00+00:00', cost=190.0, value=302.0,
             since='2026-12-09', events=[{'label': 'JOBS', 'date': '2027-01-08'}, {'label': 'CPI', 'date': '2027-01-13'}] if days > 16 else [],
             pieces=[dict(id=len(ticker) * 100 + held, held=held, since='2026-12-09', average=1.2, pnl=pnl, pnl_pct=pct)], one=one)
    l.update(kw)
    return l


def shares(ticker, held, acct, pnl, pct, share, n=1, **kw):
    l = dict(id='S|%s|%s' % (acct, ticker), account=acct, ticker=ticker, kind='shares', what='SHARES', held=held, expiry=None, days=None, soon=False,
             pnl=pnl, pnl_pct=pct, late=False, mark_at='2026-12-23T18:02:00+00:00', cost=500.0, value=512.0, average=50.0, since='2026-11-20', share_pct=share,
             pieces=[dict(id=900 + i, held=held / n, since='2026-1%d-20' % (1 + i % 2), average=50.0 + i, pnl=None if pnl is None else pnl / n, pnl_pct=pct) for i in range(n)],
             one=dict(now=51.2, day_pct=-0.4, usual_day_pct=1.0, spy1=5.0))
    l.update(kw)
    return l


def scope(**kw):
    s = dict(today=dict(state='ok', usd=38.0, pct=0.4, ud=0.6, label='Wed 12/23', finished=False, counted=3, of=3),
             open=dict(state='ok', usd=-146.0, pct=-3.1, lines=8, priced=8), room=dict(state='ok', usd=373, used_pct=75, ceiling=1500, at_risk=1127),
             moves=dict(state='ok', lines=8, left_out=[], cells=[dict(spy=s, usd=u) for s, u in ((10, -410), (5, -260), (3, -170), (-3, 190), (-5, 340), (-10, 720))]),
             spy1=dict(state='ok', usd=-58, lines=8), day1=dict(state='ok', usd=-12.0, of=5, priced=5), vol1=dict(state='ok', usd=18.0, of=5, priced=5),
             top=dict(state='ok', theme='AI', pct=46, inverse=False),
             expiry=dict(state='ok', total=1127, missing=0, days=[
                 dict(date='2026-12-30', usd=182, soon=True, lines=1), dict(date='2027-01-08', usd=145, soon=False, lines=1, event=dict(label='JOBS', date='2027-01-08')),
                 dict(date='2027-01-15', usd=600, soon=False, lines=2, event=dict(label='CPI', date='2027-01-13')), dict(date='2027-02-19', usd=200, soon=False, lines=1)]))
    s.update(kw)
    return s


def answer():
    core = scope(room=None, cash=dict(usd=4200.0, pct=57), day1=dict(state='none', usd=0, of=0, priced=0), vol1=dict(state='none', usd=0, of=0, priced=0),
                 expiry=dict(state='none', total=0, days=[]))
    del core['room']
    return dict(state='ok', version=1, built_at='2026-12-23T18:05:00+00:00', session='regular', display_only=True, age_s=1.0,
                accounts=[dict(key='A1', label='ACCT 1'), dict(key='A2', label='ACCT 2'), dict(key='A3', label='ACCT 3')],
                scopes=dict(ALL=scope(), A1=scope(), A2=core, A3=copy.deepcopy(core)),
                lines=[option('AAA', '50/45 P', 2, '2026-12-30', 7, -38.0, -21.0, 0.7), option('BBB', '120 C', 1, '2027-01-08', 16, -64.0, -44.1, 1.15),
                       option('CCC', '80/85 C', 3, '2027-01-15', 23, 112.0, 58.9, 0.45), option('DDD', '200/190 P', 1, '2027-01-15', 23, 24.0, 5.9, -0.15,
                              events=[dict(label='JOBS', date='2027-01-08'), dict(label='EARN', date='2027-01-12')]),
                       option('EEE', '30 P', 4, '2027-02-19', 58, -12.0, -6.0, 0.75, late=True, mark_at='2026-12-22T20:05:00+00:00'),
                       shares('FFF', 42, 'A2', 212.0, 3.4, 38, n=3), shares('GGG', 15, 'A2', -34.0, -2.1, 21), shares('HHH', 8, 'A3', 18.0, 1.1, 9)])


HOME = dict(state='ok', version=1, built_at='2026-12-23T18:05:00+00:00', session='regular', half_day=False, last_session='2026-12-22',
            header=dict(index_as_of='2026-12-23T18:04:00+00:00'), calls={}, tiles=[], tape={}, trend={}, next={}, kill_switch=dict(state='ok', active=False, display_state='CLEAR'), alarm=dict(on=False))
SERVED = dict(book=None, status=200, asked=[], old=[])


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        return os.path.join(ROOT, p.split('?')[0].lstrip('/') or 'v2.html')


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/v2.html' % srv.server_address[1]


def route(r):
    u, path = r.request.url, r.request.url.split('?')[0].split('127.0.0.1')[-1].split('/', 1)[-1]
    js = lambda body, status=200: r.fulfill(status=status, content_type='application/json', body=json.dumps(body))      # noqa: E731
    if path == 'api/phone/book':
        SERVED['asked'].append(u.split('?')[1] if '?' in u else '')
        return js(SERVED['book'] if SERVED['status'] == 200 else {}, SERVED['status'])
    if path == 'api/phone/home':
        return js(HOME)
    if path == 'api/v2/positions':
        return js(dict(positions=SERVED['old'], count=len(SERVED['old'])))
    return js({}, 404)


WIDE = """document.addEventListener('DOMContentLoaded', () => { const s = document.createElement('style');
  s.textContent = "@font-face{font-family:'SFMono-Regular';src:local('Courier New'),local('DejaVu Sans Mono')}@font-face{font-family:'Menlo';src:local('Courier New'),local('DejaVu Sans Mono')}";
  document.head.appendChild(s); });"""
# Past its box, cut, under 11 px, a target under 44 px, a sentence: each a list that must be empty.
LOOK = """() => { const b = document.querySelector('.r2-bookbox'), out = {past: [], cut: [], tiny: [], low: [], wide: b.scrollWidth > b.clientWidth};
  b.querySelectorAll('.r2-card,.r2-tile,.r2b-small,.r2b-row,.r2b-tabs > *').forEach(c => { const s = getComputedStyle(c), R = c.getBoundingClientRect().right - parseFloat(s.paddingRight) - parseFloat(s.borderRightWidth);
    c.querySelectorAll('span,b').forEach(n => { if (![...n.childNodes].some(k => k.nodeType === 3 && k.textContent.trim())) return;
      const q = document.createRange(); q.selectNodeContents(n); const w = q.getBoundingClientRect(), t = n.textContent.trim().slice(0, 24);
      if (w.width && w.right > R + 0.8) out.past.push(t); if (parseFloat(getComputedStyle(n).fontSize) < 11) out.tiny.push(t); }); });
  b.querySelectorAll('.r2b-id').forEach(n => n.childNodes.forEach(k => { const q = document.createRange(); q.selectNodeContents(k); if (q.getBoundingClientRect().right > n.getBoundingClientRect().right + 0.8) out.cut.push(k.textContent); }));
  b.querySelectorAll('button').forEach(n => { if (!n.offsetParent) return; const r = n.getBoundingClientRect(); if (r.height < 43.5 || r.width < 43.5) out.low.push(n.textContent.slice(0, 12)); });
  return out; }"""
CLEAN = {'past': [], 'cut': [], 'tiny': [], 'low': [], 'wide': False}


def open_page(b, q='', width=360, wait=True, files=None):
    ctx = b.new_context(viewport={'width': width, 'height': 740}, is_mobile=True, has_touch=True, timezone_id='America/Denver')
    pg = ctx.new_page()
    pg.add_init_script(WIDE)
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)) if 'GridStack' not in str(e) else None)
    pg.route('**/api/**', route)
    if files:
        pg.route('**/phone-r2-book.js*', files)
    pg.goto(BASE + q, wait_until='domcontentloaded')
    pg.wait_for_selector('#r2 .r2-screen')
    if wait:
        pg.wait_for_function('() => !!window.r2Book', timeout=15000)
    return pg, ctx, errs


def tap_book(pg):
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_selector('.r2b-row, .r2-bookbox .r2-card')
    pg.wait_for_timeout(250)


def words(pg, sel='.r2-bookbox'):
    return pg.evaluate("(s) => (document.querySelector(s) || {innerText: ''}).innerText.replace(/\\s+/g, ' ').trim()", sel)


def tile(pg, name):
    return pg.evaluate("(n) => { const t = document.querySelector('[data-b=\"' + n + '\"]'); return t && [t.innerText.replace(/\\s+/g, ' ').trim(), getComputedStyle(t.querySelector('.r2-tn')).color]; }", name)


with sync_playwright() as p:
    b = p.chromium.launch()

    # ── as drawn ──
    SERVED.update(book=answer(), status=200, asked=[])
    pg, ctx, errs = open_page(b)
    check('nothing is asked about the book before BOOK is tapped', SERVED['asked'] == [], SERVED['asked'])
    tap_book(pg)
    check('BOOK opens in the new look, on its own address', pg.evaluate("() => [location.hash, window.r2Book.isOpen(), document.documentElement.classList.contains('pp-open')]") == ['#book', True, False])
    check('TODAY, OPEN and ROOM', [tile(pg, x) for x in ('today', 'open', 'room')] == [
        ['TODAY +$38 +0.4%', rgb(LIME)], ['OPEN 8/8 \u2212$146 \u22123.1%', rgb(RED)], ['ROOM $373 75% used', rgb(WHITE)]], [tile(pg, x) for x in ('today', 'open', 'room')])
    check('the ladder, up side first', words(pg, '[data-b="moves"]') == 'IF SPY MOVES \u2248 +10% \u2212$410 +5% \u2212$260 +3% \u2212$170 \u22123% +$190 \u22125% +$340 \u221210% +$720', words(pg, '[data-b="moves"]'))
    check('what is at risk by expiry, and the report before each', words(pg, '[data-b="expiry"]') == 'AT RISK BY EXPIRY $1,127 $182 DEC 30 $145 JAN 8 JOBS $600 JAN 15 CPI $200 FEB 19', words(pg, '[data-b="expiry"]'))
    t = words(pg)
    check('a row says what, how many, when, and what it made', 'AAA 50/45 P \u00d72 DEC 30 \u00b7 7d \u2212$38 \u221221%' in t and 'BBB 120 C \u00d71 JAN 8 \u00b7 16d \u2212$64 \u221244%' in t, t)
    check('its own earnings go before a market report', 'DDD 200/190 P \u00d71 JAN 15 \u00b7 23d EARN' in t and 'CCC 80/85 C \u00d73 JAN 15 \u00b7 23d JOBS' in t, t)
    check('an old price is grey, with its day in amber', 'EEE 30 P \u00d74 FEB 19 \u00b7 58d JOBS \u2212$12 TUE' in t or 'EEE 30 P \u00d74 FEB 19 \u00b7 58d \u2212$12 TUE' in t, t)
    look = pg.evaluate(LOOK)
    check('nothing past its box, cut, under 11 px or under 44 px', look == CLEAN, look)
    long = pg.evaluate("() => [...document.querySelectorAll('.r2-bookbox span, .r2-bookbox b, .r2-bookbox button')].filter(n => n.children.length === 0).map(n => n.textContent.trim()).filter(t => t.split(/\\s+/).filter(w => /[A-Za-z]{2}/.test(w)).length > 4)")
    check('and no sentence', long == [], long)
    dots = pg.evaluate("() => [...document.querySelectorAll('.r2b-reach')].slice(0, 4).map(r => { const d = r.lastElementChild; return [Math.round((d.getBoundingClientRect().left + 5 - r.getBoundingClientRect().left) / r.getBoundingClientRect().width * 100), getComputedStyle(d).backgroundColor]; })")
    check('REACH: the tick at 65% is one usual move, green is past break-even',
          all(abs(d[0] - w) <= 1 for d, w in zip(dots, (54, 70, 46, 26))) and dots[3][1] == rgb(LIME) and dots[0][1] == rgb(WHITE), dots)

    # ── one account ──
    pg.click('[data-b-acct="A2"]')
    t = words(pg)
    check('an account without options: CASH for ROOM, no options tiles, its own lines only',
          'CASH $4,200 57%' in t and 'ONE DAY' not in t and 'AT RISK' not in t and 'REACH' not in t and 'FFF 42' in t and 'AAA' not in t and 'HHH' not in t, t)
    check('and it fits', pg.evaluate(LOOK) == CLEAN, pg.evaluate(LOOK))
    pg.click('[data-b-acct="ALL"]')

    # ── one position ──
    pg.click('[data-b-line="CCC|80/85 C"]')
    pg.wait_for_timeout(200)
    t = words(pg)
    check('the address says "one position" and never which', pg.evaluate('() => location.hash') == '#book/1' and 'CCC' not in pg.evaluate('() => location.href'))
    check('as drawn', all(x in t for x in ('CCC 80/85 C \u00d73', 'ACCT 1 \u00b7 since DEC 9', '+$112 +58.9%', 'NOW 78.90 +1.3%', 'BREAK-EVEN 80.63 needs +2.2%', 'DAYS LEFT 23 JAN 15',
          'MAX GAIN $1,310 9% made', 'MAX LOSS $190 what it cost', 'WORTH $302 if sold now', 'STOCK +$1 +$82', 'ONE DAY \u2212$7', 'VOL +1 +$9', 'BEFORE IT EXPIRES', 'RECORD A CLOSE')), t)
    check('it fits one screen, with nothing past its box', pg.evaluate(LOOK) == CLEAN and pg.evaluate("() => { const b = document.querySelector('.r2-bookbox'); return b.scrollHeight <= b.clientHeight; }"), pg.evaluate(LOOK))
    over = pg.evaluate("() => { const r = [...document.querySelectorAll('.r2b-ax .m, .r2b-line .m')].map(n => n.getBoundingClientRect()), bad = []; r.forEach((a, i) => r.forEach((b, j) => { if (i < j && Math.abs(a.top - b.top) < 5 && a.left < b.right + 2 && b.left < a.right + 2) bad.push([i, j]); })); return bad; }")
    check('no two labels of the chart or the time line touch', over == [], over)
    pg.go_back()
    pg.wait_for_timeout(200)
    check('back goes to the list', pg.evaluate("() => [location.hash, !!document.querySelector('.r2b-tabs')]") == ['#book', True])
    pg.go_back()
    pg.wait_for_timeout(200)
    check('and back again to the screens', pg.evaluate("() => [location.hash, window.r2Book.isOpen(), document.querySelector('.r2-track').hasAttribute('inert')]") == ['', False, False])
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_selector('.r2b-row')
    pg.click('#r2 .r2-deck[aria-current="page"]')
    pg.wait_for_timeout(200)
    check('AGORA leaves BOOK without loading the page again', pg.evaluate("() => [window.r2Book.isOpen(), !!document.querySelector('#r2 .r2-track')]") == [False, True])
    tap_book(pg)
    pg.click('#r2 [data-r2-key]')
    check('the ? sheet is BOOK\'s own there', words(pg, '.r2-keybox').startswith('HOW TO READ BOOK ROOM'), words(pg, '.r2-keybox'))
    pg.click('.r2-keybox [data-r2-close]')
    check('closing it leaves the screens under BOOK asleep', pg.evaluate("() => document.querySelector('.r2-track').hasAttribute('inert')"))
    check('no page error', not errs, errs)

    # ── shares: one line, three buys ──
    pg.click('[data-b-line="S|A2|FFF"]')
    pg.wait_for_timeout(200)
    t = words(pg)
    check('three buys are one line with its average, and each buy below', all(x in t for x in ('FFF 42', '3 buys since NOV 20', 'AVERAGE 50.00', 'SHARE 38%', '3 BUYS RECORD A CLOSE')) and pg.evaluate(LOOK) == CLEAN, (t, pg.evaluate(LOOK)))
    check('two or more buys: the close is chosen on the buy itself', pg.evaluate("() => [document.querySelectorAll('.r2b-act').length, document.querySelectorAll('[data-b-close]').length]") == [0, 3])
    pg.go_back()

    # ── the older panel is one tap away, and back leads here ──
    pg.evaluate("() => document.querySelector('[data-b-old]').click()")
    pg.wait_for_function("() => document.documentElement.classList.contains('pp-open')", timeout=8000)
    check('ADD, CLOSED and CASH open the older panel', pg.evaluate('() => location.hash') == '#positions')
    pg.go_back()
    pg.wait_for_timeout(500)
    check('and back returns to BOOK', pg.evaluate("() => [location.hash, window.r2Book.isOpen(), getComputedStyle(document.querySelector('#r2')).display, document.querySelectorAll('.r2b-row').length]") == ['#book', True, 'flex', 8],
          pg.evaluate("() => [location.hash, window.r2Book.isOpen(), getComputedStyle(document.querySelector('#r2')).display]"))

    # ── a close: the older form for that position, and BOOK reads again when it is in ──
    SERVED['old'] = [dict(id=303, position_id='P-CCC', ticker='CCC', structure='call_debit_spread', asset_type='OPTION', status='OPEN', account='A1', direction='LONG', quantity=3,
                          open_quantity=3, long_strike=80, short_strike=85, expiry='2027-01-15', current_price=1.0, unrealized_pnl=112.0, mark_status='OK', derived={})]
    pg.click('[data-b-line="CCC|80/85 C"]')
    pg.wait_for_timeout(150)
    pg.click('.r2b-act')
    pg.wait_for_function("() => !!document.querySelector('#c_submit')", timeout=9000)
    check('RECORD A CLOSE opens the close form of that very position', pg.evaluate("() => location.hash") == '#positions/303' and 'CCC' in pg.evaluate("() => (document.querySelector('.form-grid input') || {}).value || ''"))
    SERVED['asked'] = []
    pg.click('#c_cancel')
    pg.go_back()
    pg.wait_for_timeout(300)
    pg.evaluate("() => window.dispatchEvent(new CustomEvent('v2:book'))")
    pg.wait_for_timeout(300)
    check('when the book changed, BOOK waits for a new answer', 'fresh=1' in SERVED['asked'], SERVED['asked'])
    ctx.close()

    # ── the scroll position stays through a new answer; an older answer is asked for again soon ──
    SERVED.update(book=dict(answer(), age_s=200.0), asked=[])
    pg, ctx, errs = open_page(b)
    tap_book(pg)
    pg.evaluate("() => { document.querySelector('.r2-bookbox').scrollTop = 200; }")
    SERVED['book'] = answer()
    SERVED['book']['scopes']['ALL']['today']['usd'] = 77.0
    pg.wait_for_timeout(3300)
    check('an answer from the shelf is followed by a new one, and the list does not jump',
          tile(pg, 'today')[0] == 'TODAY +$77 +0.4%' and pg.evaluate("() => document.querySelector('.r2-bookbox').scrollTop") == 200, (tile(pg, 'today'), SERVED['asked']))
    SERVED['status'] = 503
    pg.evaluate("() => window.dispatchEvent(new CustomEvent('v2:book'))")
    pg.wait_for_timeout(300)
    check('a failed read keeps the last drawing', tile(pg, 'today')[0] == 'TODAY +$77 +0.4%')
    ctx.close()

    # ── the stock's own price: now, the last close, or one that stopped coming ──
    a = answer()
    a['lines'][0]['one'].update(now_kind='close', stock1=-0.42, day1=-0.004, vol1=0.996)
    a['lines'][1]['one'].update(now_kind='late', now_at='2026-12-23T16:47:00+00:00')
    SERVED.update(book=a, status=200)
    pg, ctx, errs = open_page(b)
    tap_book(pg)
    pg.click('[data-b-line="AAA|50/45 P"]')
    pg.wait_for_timeout(150)
    check('outside the session the tile says CLOSE', 'CLOSE 78.90 +1.3%' in words(pg) and 'NOW' not in words(pg), words(pg))
    check('under a dollar the cents are written, and nothing is $0', 'STOCK +$1 \u2212$0.42 ONE DAY $0 VOL +1 +$1' in words(pg), words(pg))
    pg.go_back()
    pg.wait_for_timeout(150)
    pg.click('[data-b-line="BBB|120 C"]')
    pg.wait_for_timeout(150)
    check('a price that stopped coming has its day (its time, on that day) in amber', 'NOW 78.90 WED' in words(pg), words(pg))
    ctx.close()

    # ── missing, partial, over, hard to fit ──
    hard = answer()
    s = hard['scopes']['ALL']
    s['today'].update(usd=-12345.6, pct=-3.4, ud=-4.0, counted=2)
    s['open'].update(usd=23456.7, pct=112.4, priced=7)
    s['room'] = dict(state='ok', usd=-310, used_pct=113, ceiling=2000, at_risk=2310)
    s['moves'].update(left_out=[dict(ticker='X', why='no beta')], cells=[dict(spy=x, usd=u) for x, u in ((10, -12410), (5, -1260), (3, -970), (-3, 1190), (-5, 9340), (-10, 22720))])
    s['vol1'] = dict(state='no_reading', of=5, priced=0)
    s['top'] = dict(state='ok', theme='Semiconductors', pct=100, inverse=False)
    s['expiry'].update(total=12345, missing=1)
    s['expiry']['days'][1]['usd'] = None
    s['expiry']['days'][3]['more'] = 3
    hard['lines'][0].update(ticker='GOOGL', what='1050/1000 P', held=10, pnl=-12345.4, pnl_pct=-91.4)
    hard['lines'][1].update(ticker='BRK.B', what='45/50/60/65', held=12, reach=None)
    hard['lines'][2].update(pnl=None, pnl_pct=None, value=None)
    hard['lines'][2]['one'].update(stock1=None, day1=None, vol1=None, made_pct=None)
    hard['lines'][5].update(held=1234.567, pnl=-23456.0, pnl_pct=-12.3)
    for width in (360, 412):
        SERVED.update(book=hard, status=200)
        pg, ctx, errs = open_page(b, width=width)
        tap_book(pg)
        look = pg.evaluate(LOOK)
        check('the hard case fits at %d px' % width, look == CLEAN, look)
        t = words(pg)
        check('what is short says so in amber, and the size that did not fit is on the second line (%d px)' % width,
              'TODAY 2/3' in t and 'OPEN 7/8' in t and '8/9' in t and '\u2265$12,345' in t and 'no price' in t and 'GOOGL 1050/1000 P \u00d710 DEC 30 \u00b7 7d' in t and 'FEB+' in t, t)
        check('over the ceiling is red', tile(pg, 'room') == ['ROOM \u2212$310 113% used', rgb(RED)], tile(pg, 'room'))
        for i in range(8):
            pg.evaluate('(i) => document.querySelectorAll(".r2b-row")[i].click()', i)
            pg.wait_for_timeout(120)
            look = pg.evaluate(LOOK)
            check('its line %d fits too (%d px)' % (i, width), look == CLEAN, look)
            pg.go_back()
            pg.wait_for_timeout(120)
        check('no page error (%d px)' % width, not errs, errs)
        ctx.close()

    # ── signed out, not reachable, not approved yet ──
    SERVED.update(book=answer(), status=401)
    pg, ctx, errs = open_page(b)
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_selector('#v2-login', timeout=8000)
    check('signed out, BOOK shows the page\'s sign-in box', pg.evaluate("() => !!document.querySelector('[data-login-back]')"))
    pg.click('[data-login-back]')
    pg.wait_for_timeout(300)
    check('its Back button leads to the screens', pg.evaluate("() => [!!document.querySelector('#v2-login'), window.r2Book.isOpen(), location.hash]") == [False, False, ''])
    ctx.close()
    SERVED.update(status=503)
    pg, ctx, errs = open_page(b)
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_timeout(500)
    check('a hub that cannot read the book gives a missing reading, not an empty book', words(pg) == 'BOOK no reading', words(pg))
    ctx.close()
    SERVED.update(status=200, asked=[])
    pg, ctx, errs = open_page(b, q='?book=old', wait=False)
    pg.wait_for_timeout(1500)
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_function("() => document.documentElement.classList.contains('pp-open')", timeout=8000)
    check('?book=old: the older panel, and the new files are not fetched',
          pg.evaluate("() => [!!window.r2Book, !!window.r2kit, location.hash]") == [False, False, '#positions'] and SERVED['asked'] == [])
    ctx.close()

    # ── a thumb quicker than the files, and files that never come ──
    SERVED['asked'] = []
    held = []
    pg, ctx, errs = open_page(b, wait=False, files=lambda r: held.append(r))
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_timeout(900)
    check('tapped before its files are here: nothing else opens meanwhile, and the button dims',
          pg.evaluate("() => [!!window.r2Book, location.hash, document.documentElement.classList.contains('pp-open'), document.querySelector('[data-r2-book]').style.opacity]") == [False, '', False, '0.5'] and len(held) == 1, len(held))
    held[0].fallback()
    pg.wait_for_selector('.r2b-row', timeout=8000)
    check('and BOOK opens when they are', pg.evaluate("() => [location.hash, document.querySelector('[data-r2-book]').style.opacity]") == ['#book', ''], pg.evaluate('() => location.hash'))
    pg.wait_for_timeout(5200)
    check('and stays', pg.evaluate('() => location.hash') == '#book', pg.evaluate('() => location.hash'))
    check('no page error with late files', not errs, errs)
    ctx.close()
    for name, again in (('five seconds without them', False), ('a second tap', True)):
        held = []
        pg, ctx, errs = open_page(b, wait=False, files=lambda r: held.append(r))
        pg.click('#r2 [data-r2-book]')
        pg.wait_for_timeout(700)
        if again:
            pg.click('#r2 [data-r2-book]')
        t0 = time.time()
        pg.wait_for_function("() => document.documentElement.classList.contains('pp-open')", timeout=8000)
        took = time.time() - t0
        check('files that hang: %s opens the older panel' % name, pg.evaluate('() => location.hash') == '#positions' and (took < 2.5 if again else took > 2.5), (took, pg.evaluate('() => location.hash')))
        held[0].fallback()
        pg.wait_for_function('() => !!window.r2Book', timeout=8000)
        pg.go_back()
        pg.wait_for_function("() => !document.documentElement.classList.contains('pp-open')", timeout=8000)
        pg.click('#r2 [data-r2-book]')
        pg.wait_for_selector('.r2b-row', timeout=8000)
        check('and the next tap, with the files here, opens the new BOOK (%s)' % name, pg.evaluate('() => location.hash') == '#book' and not errs, (pg.evaluate('() => location.hash'), errs))
        ctx.close()
    pg, ctx, errs = open_page(b, wait=False, files=lambda r: r.abort())
    pg.wait_for_timeout(1200)
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_function("() => document.documentElement.classList.contains('pp-open')", timeout=8000)
    check('files that cannot come leave the older panel under the button', pg.evaluate('() => location.hash') == '#positions', pg.evaluate('() => location.hash'))
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

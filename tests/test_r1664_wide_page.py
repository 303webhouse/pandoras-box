"""R-IV.1664, R-IV.1667: the wide page (/app on a wide window), everything the phone shows on one screen.

Run:  python tests/test_r1664_wide_page.py

EVERY FIGURE IS MADE UP (the repo is public). The market answers are the phone's own made-up ones, read out of
tests/test_r1646_phone_next_states.py, so that both pages are tested on the same figures; BOOK's are below.
"""
import copy
import http.server
import json
import os
import socketserver
import sys
import threading

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.path.dirname(HERE), 'frontend')
SCREENS = ['futures', 'flow', 'sectors', 'rates', 'vol', 'levels', 'next']
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:500] if x and not c else ''))
    if not c:
        fails.append(n)


src = open(os.path.join(HERE, 'test_r1646_phone_next_states.py'), encoding='utf-8').read()
space = {'copy': copy, 'AT': '2026-12-16T17:58:00+00:00', 'OLD': '2026-12-16T15:12:00+00:00'}
exec(src[src.index('def tile('):src.index('def set_state(')], space)       # the two functions that make the answers
MARKET = space['answers']()


def line(ticker, what, i):
    one = dict(now=78.9, now_kind='now', day_pct=1.3, usual_day_pct=1.4, max_gain=1310.0, max_loss=190.0, gain_open=False, loss_open=False, made_pct=9,
               break_even=80.63, needs_pct=2.2, range=[75.0, 82.8], line=[[72, -190], [80, -190], [85, 1310], [90, 1310]], stock1=82.0, day1=-7.2, vol1=9.1, spy1=14.0)
    return dict(id='%s|%s' % (ticker, what), account='A1', ticker=ticker, kind='option', what=what, held=i, expiry='2027-01-15', days=23, soon=False, pnl=112.0, pnl_pct=58.9,
                reach=0.45, late=False, mark_at='2026-12-23T18:02:00+00:00', cost=190.0, value=302.0, since='2026-12-09', events=[dict(label='CPI', date='2027-01-13')],
                pieces=[dict(id=300 + i, held=i, since='2026-12-09', average=1.2, pnl=112.0, pnl_pct=58.9)], one=one)


SCOPE = dict(today=dict(state='ok', usd=38.0, pct=0.4, ud=0.6, label='Wed 12/23', finished=False, counted=2, of=2), open=dict(state='ok', usd=224.0, pct=58.9, lines=2, priced=2),
             room=dict(state='ok', usd=373, used_pct=75), moves=dict(state='ok', lines=2, left_out=[], cells=[dict(spy=s, usd=u) for s, u in ((10, -410), (5, -260), (3, -170), (-3, 190), (-5, 340), (-10, 720))]),
             spy1=dict(state='ok', usd=-58, lines=2), day1=dict(state='ok', usd=-12.0, of=2, priced=2), vol1=dict(state='ok', usd=18.0, of=2, priced=2),
             top=dict(state='ok', theme='AI', pct=46), expiry=dict(state='ok', total=380, missing=0, days=[dict(date='2027-01-15', usd=380, soon=False, lines=2)]))
BOOK = dict(state='ok', version=1, built_at='2026-12-23T18:05:00+00:00', session='regular', display_only=True, age_s=1.0, accounts=[dict(key='A1', label='ACCT 1'), dict(key='A2', label='ACCT 2')],
            scopes=dict(ALL=SCOPE, A1=SCOPE, A2=dict(SCOPE, moves=dict(state='no_reading'), expiry=dict(state='none', days=[]))), lines=[line('AAA', '80/85 C', 3), line('BBB', '120 C', 1)])
OLD_ROW = [dict(id=303, position_id='P-AAA', ticker='AAA', structure='call_debit_spread', asset_type='OPTION', status='OPEN', account='A1', direction='LONG', quantity=3, open_quantity=3,
                long_strike=80, short_strike=85, expiry='2027-01-15', current_price=1.0, unrealized_pnl=112.0, mark_status='OK', derived={})]
SERVED = dict(market=MARKET, home=200, book=200, asked=[])


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)      # as production serves /app


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/v2.html' % srv.server_address[1]


def route(r):
    path = r.request.url.split('?')[0].split('/api/')[1]
    SERVED['asked'].append(path)
    js = lambda body, status=200: r.fulfill(status=status, content_type='application/json', body=json.dumps(body))      # noqa: E731
    if path == 'phone/book':
        return js(BOOK if SERVED['book'] == 200 else {}, SERVED['book'])
    if path == 'phone/home':
        return js(SERVED['market']['home'] if SERVED['home'] == 200 else {}, SERVED['home'])
    if path.startswith('phone/screen/'):
        return js(SERVED['market']['screens'][path.rsplit('/', 1)[1]])
    if path == 'v2/positions':
        return js(dict(positions=OLD_ROW, count=1))
    return js({}, 404)


LOOK = """() => { const out = {past: [], tiny: [], wide: document.documentElement.scrollWidth > innerWidth};
  document.querySelectorAll('#r2 .r2-card, #r2 .r2-tile, #r2 .r2-call, #r2 .r2b-small, #r2 .r2b-row').forEach(c => { const s = getComputedStyle(c), R = c.getBoundingClientRect().right - parseFloat(s.paddingRight) - parseFloat(s.borderRightWidth);
    c.querySelectorAll('span,b').forEach(n => { if (![...n.childNodes].some(k => k.nodeType === 3 && k.textContent.trim())) return;
      const q = document.createRange(); q.selectNodeContents(n); const w = q.getBoundingClientRect(), t = n.textContent.trim().slice(0, 24);
      if (w.width && w.right > R + 0.8) out.past.push(t); if (w.width && parseFloat(getComputedStyle(n).fontSize) < 11) out.tiny.push(t); }); });
  return out; }"""
COLUMNS = "() => [...document.querySelectorAll('.r2w-col')].map(c => [...c.children].filter(s => !s.hidden).map(s => s.dataset.w))"


def words(pg, sel):
    return pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => n.innerText).join(' ').replace(/\\s+/g, ' ').trim()", sel)


def open_page(b, q='', width=1920, height=1100, wait='.r2b-row', block=None, first='', **more):
    ctx = b.new_context(viewport={'width': width, 'height': height}, timezone_id='America/Denver', **more)
    pg = ctx.new_page()
    if first:
        pg.add_init_script(first)
    errs, files = [], []
    pg.on('pageerror', lambda e: errs.append(str(e)) if 'GridStack' not in str(e) else None)
    pg.on('request', lambda r: files.append(r.url.split('/')[-1].split('?')[0]) if '/assets/phone-r2/' in r.url else None)
    pg.route('**/api/**', route)
    if block:
        pg.route(block, lambda r: r.abort())
    SERVED['asked'] = []
    pg.goto(BASE + q, wait_until='domcontentloaded')
    if wait:
        pg.wait_for_selector(wait, timeout=15000)
        pg.wait_for_timeout(500)
    return pg, ctx, errs, files


with sync_playwright() as p:
    b = p.chromium.launch()

    # ── one screen, five columns ──
    pg, ctx, errs, files = open_page(b)
    check('five columns, every part of the phone in one of them', pg.evaluate(COLUMNS) == [
        ['levels', 'next'], ['futures', 'rates'], ['flow', 'sectors', 'breadth', 'world'], ['vol', 'calendar'], ['book']], pg.evaluate(COLUMNS))
    strip = words(pg, '.r2w-strip')
    check('the four calls and the nine tiles on top', all(x in strip for x in ('BIAS 63 TORO MINOR', 'REGIME DAY 4 UPTREND', 'CROWD 1 OF 2 BULLS CROWDED', 'PREMIUM 17.7 / 12.9 RICH', 'SPY +2.31%', 'OIL +1.60% USO 78.12', 'GOLD +0.52% GLD 401.70'))
          and pg.evaluate("() => document.querySelectorAll('.r2w-strip .r2-call').length + '/' + document.querySelectorAll('.r2w-strip .r2-tile').length") == '4/9', strip)
    look = pg.evaluate(LOOK)
    check('nothing past its box, nothing under 11 px, no sideways scroll', look == {'past': [], 'tiny': [], 'wide': False}, look)
    check('it asks for the phone\'s answers and BOOK, and nothing of the older desktop\'s', sorted(set(SERVED['asked'])) == sorted(['phone/home', 'phone/book'] + ['phone/screen/' + s for s in SCREENS]), sorted(set(SERVED['asked'])))
    check('the older desktop is not shown', pg.evaluate("() => ['.v2-topbar', '.v2-page', '.deck-bar'].every(s => getComputedStyle(document.querySelector(s)).display === 'none')"))
    wide = {s: words(pg, '[data-w="%s"] .r2w-body' % s) for s in ('futures', 'flow', 'rates', 'vol', 'levels')}
    wide['next'] = words(pg, '[data-w="next"] .r2w-body, [data-w="calendar"] .r2w-body')
    wide['sectors'] = words(pg, '[data-w="sectors"] .r2w-body') + ' ' + words(pg, '[data-w="breadth"] .r2w-body')

    # ── BOOK is a column of its own ──
    check('BOOK is there without a tap', 'TODAY +$38 +0.4%' in words(pg, '[data-w="book"]') and 'AAA 80/85 C' in words(pg, '[data-w="book"]'), words(pg, '[data-w="book"]'))
    pg.click('[data-b-line="AAA|80/85 C"]')
    t = words(pg, '[data-w="book"]')
    check('a position opens in its column, and the address does not change', 'BREAK-EVEN 80.63' in t and 'RECORD A CLOSE' in t and pg.evaluate('() => location.hash') == '' and pg.evaluate(LOOK)['past'] == [], t)
    pg.click('.r2b-x')
    check('and closes again', 'SOONEST FIRST' in words(pg, '[data-w="book"]'))
    pg.click('[data-b-acct="A2"]')
    check('the account buttons work', 'AAA' not in words(pg, '[data-w="book"]'))
    pg.click('[data-b-acct="ALL"]')

    # ── the key, the window's width ──
    pg.click('#r2 [data-r2-key]')
    k = words(pg, '.r2w-key')
    check('the ? sheet has every screen\'s key and BOOK\'s', all(('HOW TO READ ' + x) in k for x in ('HOME', 'LEVELS', 'MARKETS', 'FLOW', 'SECTORS', 'RATES', 'VOL', 'NEXT', 'BOOK')) and k.count('CLOSE') >= 1, k[:300])
    pg.keyboard.press('Escape')
    check('Escape closes it', pg.evaluate("() => document.querySelector('.r2w-key').hidden"))
    for width, n in ((1440, 4), (1100, 3), (800, 2), (1920, 5)):
        pg.set_viewport_size({'width': width, 'height': 1100})
        pg.wait_for_timeout(250)
        got, look = pg.evaluate(COLUMNS), pg.evaluate(LOOK)
        check('%d px: %d columns, the same eleven parts, nothing past its box' % (width, n),
              len(got) == n and sorted(sum(got, [])) == sorted(['levels', 'next', 'breadth', 'futures', 'rates', 'flow', 'sectors', 'vol', 'calendar', 'world', 'book']) and look == {'past': [], 'tiny': [], 'wide': False}, (got, look))
    check('the cards moved with their columns', words(pg, '[data-w="flow"] .r2w-body') == wide['flow'])
    check('no page error', not errs, errs)

    # ── RECORD A CLOSE opens the older panel over this page ──
    pg.click('[data-b-line="AAA|80/85 C"]')
    pg.click('.r2b-act')
    pg.wait_for_function("() => !!document.querySelector('#c_submit')", timeout=12000)
    check('RECORD A CLOSE opens the close form, on top', pg.evaluate("() => { const f = document.querySelector('#c_submit').getBoundingClientRect(), e = document.elementFromPoint(f.x + f.width / 2, f.y + f.height / 2); return !!e && !!e.closest('.modal, [class*=modal]'); }"))
    ctx.close()

    # ── the phone says the same ──
    pg, ctx, errs, files = open_page(b, width=360, height=740, wait='#r2 .r2-screen')
    said = {}
    for i, s in enumerate(SCREENS, 1):
        pg.evaluate('(i) => { const t = document.querySelector(".r2-track"); t.scrollTo({left: i * t.clientWidth, behavior: "instant"}); }', i)
        pg.wait_for_timeout(350)
        said[s] = words(pg, '[data-r2-n="%d"] > :not(.r2-pills):not(.r2-dots)' % i)
    check('card for card, the wide page says what the phone says', said == wide, [(s, said[s][:120], wide[s][:120]) for s in SCREENS if said[s] != wide[s]])
    check('the phone fetches none of the wide page\'s files', not [f for f in files if f.startswith('desk-')], files)
    ctx.close()

    # ── the alarm, a late answer, signed out ──
    m = copy.deepcopy(MARKET)
    m['home']['alarm'] = dict(on=True, side='down', what='SPY', pct=-4.2, usual_x=4.1, curve=dict(ratio=1.06, word='STRESS'), sectors=dict(word='ONE TRADE', same_way=11, of=11), bonds=dict(word='CUSHION', pct=0.8))
    SERVED['market'] = m
    pg, ctx, errs, files = open_page(b)
    t = words(pg, '.r2w-alarm')
    check('the alarm band is above everything', '\u22124.2%' in t and '4.1\u00d7 A NORMAL DAY' in t and 'CURVE STRESS' in t and pg.evaluate(LOOK)['past'] == [], t)
    SERVED.update(market=MARKET, home=503)
    pg.wait_for_timeout(15500)
    check('a failed read keeps the last drawing', 'TORO MINOR' in words(pg, '.r2w-strip'))
    check('no page error there', not errs, errs)
    ctx.close()
    SERVED.update(home=200, book=401)
    pg, ctx, errs, files = open_page(b, wait='#v2-login')
    check('signed out, the page asks for the password as the desktop always has', pg.evaluate("() => !document.querySelector('[data-login-back]') && !!document.querySelector('#v2pw')"))
    ctx.close()
    SERVED['book'] = 200

    # ── the older desktop is one click away, and its own addresses still open it ──
    OLDER = "() => [!!document.querySelector('#r2'), !!window.r2draw, getComputedStyle(document.querySelector('.v2-page')).display !== 'none', getComputedStyle(document.querySelector('.v2-topbar')).display !== 'none']"
    for q in ('?wide=old', '?phone=classic', '?phone=old', '#positions'):
        pg, ctx, errs, files = open_page(b, q=q, wait='.v2-page')
        pg.wait_for_timeout(1200)
        check('%s is the older desktop, and fetches nothing of this look' % q, not files and pg.evaluate(OLDER) == [False, False, True, True], (files, pg.evaluate(OLDER)))
        if q == '?wide=old':
            check('it leads back to the new look', pg.evaluate("() => [...document.querySelectorAll('.v2-topbar a')].map(a => a.getAttribute('href') + ' ' + a.textContent)")[0] == '/app New look \u2192')
        ctx.close()
    pg, ctx, errs, files = open_page(b)
    check('CLASSIC is in the header', pg.evaluate("() => [...document.querySelectorAll('.r2w-decks a')].map(a => a.textContent + ' ' + a.getAttribute('href'))")
          == ['AGORA /app', 'STATER /app/stater', 'ABACUS /app/analytics', 'CLASSIC /app?wide=old'])

    # ── the window's width decides which page it is ──
    pg.set_viewport_size({'width': 600, 'height': 900})
    pg.wait_for_selector('#r2 .r2-track', timeout=15000)
    check('made narrow, it is the phone', pg.evaluate("() => [!!document.querySelector('.r2-desk'), document.documentElement.classList.contains('r2w-on')]") == [False, False])
    pg.set_viewport_size({'width': 1920, 'height': 1100})
    pg.wait_for_selector('.r2-desk .r2b-row', timeout=15000)
    check('made wide again, it is the wide page', pg.evaluate("() => [!!document.querySelector('.r2-track'), document.documentElement.classList.contains('r2w-on')]") == [False, True])
    check('no page error on the way', not errs, errs)
    ctx.close()

    # ── a phone on its side is still a phone, also one that says its screen is a mouse, as every Galaxy does ──
    GALAXY = """(() => { const real = window.matchMedia.bind(window);
      window.matchMedia = (q) => real(q.replace('(hover: none)', '(max-width: 0px)').replace('(pointer: coarse)', '(max-width: 0px)')
        .replace('(hover: hover)', '(min-width: 1px)').replace('(pointer: fine)', '(min-width: 1px)')); })()"""
    for name, says in (('a phone', ''), ('a Galaxy', GALAXY)):
        pg, ctx, errs, files = open_page(b, width=360, height=780, wait='#r2 .r2-screen', first=says, is_mobile=True, has_touch=True, screen={'width': 360, 'height': 780})
        pg.evaluate("() => { window.__same = 1; }")
        pg.set_viewport_size({'width': 780, 'height': 360})
        pg.wait_for_timeout(1500)
        check('%s turned on its side keeps its page' % name, pg.evaluate("() => [window.__same, window.pv2New, document.documentElement.classList.contains('r2w-on')]") == [1, False, False], pg.evaluate("() => [window.__same, window.pv2New]"))
        pg.set_viewport_size({'width': 360, 'height': 780})
        pg.wait_for_timeout(600)
        check('%s upright again is where it was' % name, pg.evaluate("() => [window.__same, getComputedStyle(document.querySelector('#r2')).display]") == [1, 'flex'] and not [f for f in files if f.startswith('desk-')], files)
        ctx.close()
    pg, ctx, errs, files = open_page(b, width=1100, height=820, is_mobile=True, has_touch=True, screen={'width': 1100, 'height': 820})
    check('a tablet on its side gets the wide page', pg.evaluate("() => document.documentElement.classList.contains('r2w-on')"))
    ctx.close()

    # ── without BOOK's file its column says so, and leads to the older panel ──
    pg, ctx, errs, files = open_page(b, wait='.r2w-strip .r2-tile', block='**/phone-r2-book.js*')
    pg.wait_for_selector('[data-w-old]', timeout=14000)
    check('no BOOK file: "no reading" and a way to the older panel', words(pg, '[data-w="book"] .r2w-body') == 'BOOK no reading POSITIONS', words(pg, '[data-w="book"] .r2w-body'))
    pg.click('[data-w-old]')
    pg.wait_for_function("() => !!document.querySelector('.pp-panel.open')", timeout=12000)
    check('and that way opens it', pg.evaluate('() => location.hash') == '#positions')
    ctx.close()

    # ── when it cannot load, the older desktop comes by itself ──
    for f in ('phone-r2.css', 'phone-r2.js', 'desk-r2.js'):
        pg, ctx, errs, files = open_page(b, wait=None, block='**/' + f + '*')
        try:
            pg.wait_for_url('**wide=old', timeout=14000)
            pg.wait_for_selector('.v2-page', timeout=8000)
        except Exception as e:
            say(str(e)[:200])
        check('without %s: the older desktop' % f, 'wide=old' in pg.url and pg.evaluate(OLDER)[2:] == [True, True], pg.url)
        ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

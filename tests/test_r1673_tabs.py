"""R-IV.1673(a): the phone's buttons stay where they are; a swipe moves the data under them, and the light runs along.

Run:  python tests/test_r1673_tabs.py

Swipes are real touches (the browser scrolls and snaps by itself). EVERY FIGURE IS MADE UP (the repo is public).

IN A FULL BROWSER, not in the headless shell that playwright starts by itself: that one leaves a swipe between two
screens when the page draws anything while they move (seen on Windows with 149, every time). The full Chromium of
the same version, Chrome 159 and Edge 159 bring every swipe to its screen, at a sixth of the speed as well.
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

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.path.dirname(HERE), 'frontend')
src = open(os.path.join(HERE, 'test_r1646_phone_next_states.py'), encoding='utf-8').read()      # its made-up answers
ns = {'copy': copy, 'AT': '2026-12-16T17:58:00+00:00', 'OLD': '2026-12-16T15:12:00+00:00'}
exec(src[src.index('def tile('):src.index('def set_state(')], ns)
A = ns['answers']()
fails = []


def check(n, c, x=''):
    print((('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:500] if x != '' and not c else '')).encode('ascii', 'replace').decode('ascii'))
    if not c:
        fails.append(n)


def share(i, account, usd):
    piece = {'id': i, 'held': 10, 'average': 50.0, 'since': '2026-12-01', 'pnl': usd, 'pnl_pct': 2.0}
    return {'id': 'S%d' % i, 'kind': 'shares', 'ticker': 'AAA'[:2] + chr(65 + i % 26), 'what': '', 'account': account, 'held': 10, 'average': 50.0, 'cost': 500, 'value': 500 + usd,
            'pnl': usd, 'pnl_pct': 2.0, 'share_pct': 12, 'since': '2026-12-01', 'pieces': [piece], 'one': {'now': 51.0, 'now_kind': 'live', 'day_pct': 0.4, 'usual_day_pct': 1.1, 'spy1': 5}}


def book(n):
    scope = {'today': {'state': 'ok', 'usd': n, 'pct': 0.2, 'ud': 0.3, 'counted': 3, 'of': 3}, 'open': {'state': 'ok', 'usd': n * 2, 'pct': 1.0, 'lines': 3, 'priced': 3},
             'cash': {'usd': 1000 + n, 'pct': 40}, 'spy1': {'state': 'ok', 'usd': 9}, 'top': {'state': 'ok', 'theme': 'Semiconductors', 'pct': 20}}
    accounts = [{'key': k, 'label': k} for k in ('ONE', 'TWO', 'THREE')]
    return {'state': 'ok', 'built_at': '2026-12-16T18:00:00+00:00', 'age_s': 1, 'accounts': accounts, 'scopes': {k: copy.deepcopy(scope) for k in ('ALL', 'ONE', 'TWO', 'THREE')},
            'lines': [share(i, ('ONE', 'TWO', 'THREE')[i % 3], n + i) for i in range(18)]}


SERVED = {'book': 100, 'asked': [], 'hold': False, 'held': []}


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        return os.path.join(ROOT, p.split('?')[0].lstrip('/') or 'v2.html')


def answer(r):
    u = r.request.url.split('?')[0]
    if '/api/phone/' not in u:
        return r.fulfill(status=404, content_type='application/json', body='{}')
    name = u.rsplit('/', 1)[1]
    d = book(SERVED['book']) if name == 'book' else A['home'] if name == 'home' else A['screens'][name]
    r.fulfill(status=200, content_type='application/json', body=json.dumps(d))


def route(r):
    u = r.request.url.split('?')[0]
    if '/api/phone/' in u:
        SERVED['asked'].append(u.rsplit('/', 1)[1])
        if SERVED['hold']:
            return SERVED['held'].append(r)
    answer(r)


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/v2.html' % srv.server_address[1]
# Home is asked for every 0.25 s here and not every 15, so that every swipe meets fresh answers.
FAST = "(() => { const o = window.setInterval; window.setInterval = (f, t, ...a) => o(f, t === 15000 && window.__fast ? 250 : t, ...a); })()"
# Every frame: where the screens stand, where the row stands, and how often something inside a screen was drawn while they moved.
WATCH = """() => { const t = document.querySelector('.r2-track'), bar = document.querySelector('.r2-bar'), row = document.querySelector('.r2-pills'), w = t.getBoundingClientRect().width; window.__log = [];
  window.__drawn = 0; window.__mo = new MutationObserver(l => l.forEach(m => { const p = t.scrollLeft / w; if (Math.abs(p - Math.round(p)) > 0.02 && m.target.closest && m.target.closest('.r2-screen')) window.__drawn++; }));
  window.__mo.observe(t, {subtree: true, childList: true});
  const f = () => { window.__log.push([t.scrollLeft / w, bar.getBoundingClientRect().left, row.scrollLeft]); window.__raf = requestAnimationFrame(f); }; f(); }"""
DONE = "() => { cancelAnimationFrame(window.__raf); window.__mo.disconnect(); return {log: window.__log, drawn: window.__drawn}; }"
# At rest: the light's box against the button that is on, and whether that button can be seen whole.
LIGHT = """() => { const row = document.querySelector('.r2-pills'), lit = document.querySelector('.r2-lit'), on = row.querySelector('[aria-current="true"]'), m = /inset\\(0(?:px)? ([\\d.]+)px 0(?:px)? ([\\d.]+)px/.exec(getComputedStyle(lit).clipPath);
  if (!on) return {on: null}; const l = lit.getBoundingClientRect(), b = on.getBoundingClientRect();
  return {on: on.textContent, left: l.left + Number(m[2]) - b.left, right: l.right - Number(m[1]) - b.right, seen: b.left >= -0.5 && b.right <= innerWidth + 0.5, of: row.parentNode.getBoundingClientRect().left,
    top: Math.round(b.top), dots: [...document.querySelectorAll('.r2-dots i')].map(d => Math.round(d.getBoundingClientRect().width)), says: document.querySelector('.r2-dots').getAttribute('aria-label')}; }"""


def open_page(b, fast=False, width=360, motion='no-preference'):
    SERVED.update(asked=[], hold=False, held=[], book=100)
    ctx = b.new_context(viewport={'width': width, 'height': 740}, is_mobile=True, has_touch=True, device_scale_factor=2, timezone_id='America/Denver', reduced_motion=motion)
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)) if 'GridStack' not in str(e) else None)
    if fast:
        pg.add_init_script('window.__fast = true')
    pg.add_init_script(FAST)
    pg.route('**/api/**', route)
    pg.goto(BASE, wait_until='domcontentloaded')
    pg.wait_for_selector('#r2 .r2-screen .r2-tn')
    pg.wait_for_function('() => !!window.r2Book', timeout=15000)
    for _ in range(60):                                                  # every screen has been asked for once
        if len(set(SERVED['asked'])) >= 8:
            break
        pg.wait_for_timeout(100)
    pg.wait_for_timeout(300)
    return pg, ctx, errs


def touch(cdp, kind, *at):
    cdp.send('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [{'x': x, 'y': y} for x, y in at]})


def swipe(pg, cdp, dx, lift=True, y=430):
    x0 = 320 if dx < 0 else 40
    touch(cdp, 'touchStart', (x0, y))
    for i in range(1, 17):
        touch(cdp, 'touchMove', (x0 + dx * i / 16, y))
        time.sleep(1 / 60)
    if lift:
        touch(cdp, 'touchEnd')
        rest(pg)


def rest(pg):
    """Until the screens have stood still for a third of a second, however slow this machine is."""
    pg.evaluate("""() => new Promise(done => { const t = document.querySelector('.r2-track'); let at = t.scrollLeft, since = performance.now(), n = 0;
      const f = () => { if (t.scrollLeft !== at) { at = t.scrollLeft; since = performance.now(); } if (performance.now() - since > 330 || ++n > 600) done(); else requestAnimationFrame(f); }; f(); })""")
    pg.wait_for_timeout(200)


def stand(pg, n):
    pg.evaluate("(n) => { const t = document.querySelector('.r2-track'); t.scrollTo({left: n * t.getBoundingClientRect().width, behavior: 'instant'}); }", n)
    rest(pg)


def browser(p):
    try:
        return p.chromium.launch(channel='chromium')
    except Exception:                                                    # not installed here: the shell, as before
        return p.chromium.launch()


with sync_playwright() as p:
    b = browser(p)

    # one row, of its own
    pg, ctx, errs = open_page(b)
    pg.evaluate("() => { window.__was = [...document.querySelectorAll('.r2-pills button'), ...document.querySelectorAll('.r2-dots i')]; }")
    got = pg.evaluate("() => [document.querySelectorAll('.r2-pills').length, document.querySelectorAll('.r2-screen .r2-pill, .r2-screen .r2-dots').length, document.querySelectorAll('.r2-dots').length, window.__was.length]")
    check('one row of seven buttons and one row of eight dots, and none inside a screen', got == [1, 0, 1, 15], got)
    check('every screen was asked for once, one after the other, after Home', SERVED['asked'][:1] == ['home'] and sorted(x for x in SERVED['asked'] if x not in ('home', 'book')) == sorted(A['screens']), SERVED['asked'])
    check('on Home the row is out of sight', pg.evaluate("() => document.querySelector('.r2-bar').getBoundingClientRect().left") >= 360)
    names = ('FUTURES', 'FLOW', 'SECTORS', 'RATES', 'VOL', 'LEVELS', 'NEXT')
    for width in (360, 412):
        if width != 360:
            pg.set_viewport_size({'width': width, 'height': 740})
            pg.wait_for_timeout(300)
        bad = []
        for n, name in enumerate(names, 1):
            stand(pg, n)
            g = pg.evaluate(LIGHT)
            if g['on'] != name or abs(g['left']) > 0.6 or abs(g['right']) > 0.6 or not g['seen'] or abs(g['of']) > 0.6 or g['top'] != 51 or g['dots'] != [16 if i == n else 6 for i in range(8)] or g['says'] != '%d of 8' % (n + 1):
                bad.append(g)
        check('at rest the light, the dot and the word are on the right one, and it can be seen whole (%d px)' % width, not bad, bad)
    pg.set_viewport_size({'width': 360, 'height': 740})
    stand(pg, 2)
    half = pg.evaluate("""() => { const t = document.querySelector('.r2-track'), row = document.querySelector('.r2-pills'), k = [...row.querySelectorAll('button')]; t.style.scrollSnapType = 'none'; t.scrollTo({left: 2.5 * t.clientWidth, behavior: 'instant'});
      return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => { const m = /inset\\(0(?:px)? ([\\d.]+)px 0(?:px)? ([\\d.]+)px/.exec(getComputedStyle(row.querySelector('.r2-lit')).clipPath), L = row.querySelector('.r2-lit').getBoundingClientRect(), a = k[1].getBoundingClientRect(), c = k[2].getBoundingClientRect();
        t.style.scrollSnapType = ''; done([Number(m[2]), (a.left + c.left) / 2 - L.left, L.width - Number(m[1]) - Number(m[2]), (a.width + c.width) / 2]); }))); }""")
    check('half way between two screens the light is half way between two buttons, and half way between their widths', abs(half[0] - half[1]) < 0.6 and abs(half[2] - half[3]) < 0.6, half)
    pg.wait_for_timeout(400)

    # a finger
    cdp = ctx.new_cdp_session(pg)
    stand(pg, 1)
    pg.evaluate(WATCH)
    for _ in range(3):
        swipe(pg, cdp, -240)
    swipe(pg, cdp, 240)
    got = pg.evaluate(DONE)
    check('four swipes: the row never left its place', len(got['log']) > 60 and all(abs(x[1]) < 0.6 for x in got['log']), [x for x in got['log'] if abs(x[1]) >= 0.6][:4])
    g = pg.evaluate(LIGHT)
    check('and the light stands on the third screen', g['on'] == 'SECTORS' and abs(g['left']) < 0.6, g)

    # the page's class changes on its own (the head does it eight seconds after opening): a swipe must not notice
    where = "() => document.querySelector('.r2-track').scrollLeft"
    stand(pg, 2)
    swipe(pg, cdp, -200, lift=False)
    at = pg.evaluate(where)
    pg.evaluate("() => document.documentElement.classList.add('made-up')")
    pg.wait_for_timeout(150)
    still = pg.evaluate(where)
    touch(cdp, 'touchEnd')
    rest(pg)
    end = pg.evaluate(where)
    check('a change of the page\'s class in the middle of a swipe moves nothing', at > 780 and abs(still - at) < 2 and end == 1080, (at, still, end))
    stand(pg, 3)

    # a tap on a far button, after a thumb has moved the row to it. Every screen was last read a minute ago.
    pg.evaluate("() => { const at = window.r2draw.live.at; Object.keys(at).forEach(k => { at[k] -= 60000; }); }")
    n = len(SERVED['asked'])
    pg.evaluate("() => { document.querySelector('.r2-pills').scrollLeft = 9999; }")
    pg.wait_for_timeout(100)
    pg.evaluate(WATCH)
    pg.tap('.r2-pills button:nth-of-type(7)')
    pg.wait_for_timeout(500)
    rest(pg)
    got = pg.evaluate(DONE)
    rows = [x[2] for x in got['log']]
    g = pg.evaluate(LIGHT)
    check('a tapped button: its screen comes and the light runs there', g['on'] == 'NEXT' and abs(g['left']) < 0.6 and len(set(round(x[0], 2) for x in got['log'])) > 5, g)
    check('a row that a thumb had moved does not jump back first', max(rows) - min(rows) < 1.5, (min(rows), max(rows)))
    check('the screens it passed were not read, the one it reached was', not [x for x in SERVED['asked'][n:] if x not in ('home', 'book', 'next')] and 'next' in SERVED['asked'][n:], SERVED['asked'][n:])
    pg.tap('.r2-brand')
    pg.wait_for_timeout(500)
    rest(pg)
    check('PANDORA leads Home, and the row leaves with the screens', pg.evaluate("() => [document.querySelector('.r2-track').scrollLeft, document.querySelector('.r2-bar').getBoundingClientRect().left >= 360, document.querySelectorAll('[aria-current=\"true\"]').length]") == [0, True, 0])
    check('they are still the same buttons and dots', pg.evaluate("() => { const n = [...document.querySelectorAll('.r2-pills button'), ...document.querySelectorAll('.r2-dots i')]; return n.length === 15 && n.every((x, i) => x === window.__was[i]); }"))
    check('no page error', not errs, errs)
    ctx.close()

    # fresh answers all the time: before this, each one that came in the middle of a swipe threw the screens back
    pg, ctx, errs = open_page(b, fast=True)
    cdp = ctx.new_cdp_session(pg)
    stand(pg, 1)
    back, drawn, ends = [], 0, []
    for dx, want in ((-240, 2), (-240, 3), (-240, 4), (240, 3), (240, 2)):
        pg.evaluate(WATCH)
        swipe(pg, cdp, dx)
        got = pg.evaluate(DONE)
        s = 1 if dx < 0 else -1
        ps = [x[0] for x in got['log']]
        held = [v for v in ps if abs(v - (want - s)) < 0.6]                # while the finger leads it
        back += [(round(x, 3), round(y, 3)) for x, y in zip(held, held[1:]) if (y - x) * s < -0.02]
        drawn += got['drawn']
        ends.append(round(ps[-1], 2) == want)
    reads = SERVED['asked'].count('home')
    check('with an answer four times a second no swipe is thrown back, and each one arrives', not back and all(ends) and reads > 15, (back, ends, reads))
    check('nothing is drawn into a screen while the screens move', drawn == 0, drawn)
    # a finger that rests on the screens holds the drawing; lifted, it comes
    SERVED['hold'] = True
    A['home']['tiles'][0]['last'] = 777.77
    A['screens']['flow']['tide']['net'] = 777e6
    pg.wait_for_timeout(400)
    swipe(pg, cdp, -60, lift=False)
    SERVED['hold'] = False
    for r in SERVED['held']:
        answer(r)
    SERVED['held'] = []
    pg.wait_for_timeout(700)
    mid = pg.evaluate("() => document.querySelector('[data-r2-n=\"0\"]').innerText.includes('777.77')")
    touch(cdp, 'touchEnd')
    pg.wait_for_timeout(900)
    after = pg.evaluate("() => document.querySelector('[data-r2-n=\"0\"]').innerText.includes('777.77')")
    check('an answer that comes under a resting finger waits, and is drawn once it lifts', (mid, after) == (False, True), (mid, after))
    A['home']['tiles'][0]['last'] = 612.4
    check('no page error with answers all the time', not errs, errs)
    ctx.close()

    # with less motion asked for, a tap goes there at once and the light with it
    pg, ctx, errs = open_page(b, motion='reduce')
    stand(pg, 1)
    pg.tap('.r2-pills button:nth-of-type(3)')
    pg.wait_for_timeout(250)
    g = pg.evaluate(LIGHT)
    check('with less motion: at once, and the light is right', g['on'] == 'SECTORS' and abs(g['left']) < 0.6 and pg.evaluate("() => document.querySelector('.r2-track').scrollLeft") == 1080, g)
    ctx.close()

    # BOOK's account buttons: the same rule
    pg, ctx, errs = open_page(b)
    pg.tap('#r2 [data-r2-book]')
    pg.wait_for_selector('.r2b-row')
    pg.wait_for_timeout(300)
    BOOK_LIGHT = """() => { const t = document.querySelector('.r2b-tabs'), lit = t.querySelector('.r2b-lit'), on = t.querySelector('[aria-selected="true"]'), l = lit.getBoundingClientRect(), b = on.getBoundingClientRect(), m = /inset\\(([^)]*)\\)/.exec(getComputedStyle(lit).clipPath.replace(/calc\\(([^)]*)\\)/g, (_, x) => { const q = /(-?[\\d.]+)%\\s*([+-])\\s*([\\d.]+)px/.exec(x); return q ? (Number(q[1]) / 100 * l.width + (q[2] === '-' ? -1 : 1) * Number(q[3])) + 'px' : x; }));
      const v = m[1].split(' round')[0].split(/\\s+/).map(x => /%$/.test(x) ? parseFloat(x) / 100 * l.width : parseFloat(x)); return {on: on.textContent, left: l.left + v[3] - b.left, right: l.right - v[1] - b.right, n: t.querySelectorAll('button').length, top: Math.round(b.top)}; }"""
    pg.evaluate("() => { window.__tabs = [...document.querySelectorAll('.r2b-tabs button')]; }")
    bad = []
    for i, name in enumerate(('ALL', 'ONE', 'TWO', 'THREE')):
        pg.evaluate("(i) => document.querySelectorAll('.r2b-tabs button')[i].click()", i)
        first = pg.evaluate("() => getComputedStyle(document.querySelector('.r2b-lit')).clipPath")
        pg.wait_for_timeout(120)
        way = pg.evaluate("() => getComputedStyle(document.querySelector('.r2b-lit')).clipPath")
        pg.wait_for_timeout(330)
        g = pg.evaluate(BOOK_LIGHT)
        if g['on'] != name or g['n'] != 4 or abs(g['left']) > 0.8 or abs(g['right']) > 0.8 or (i and way in (first, pg.evaluate("() => getComputedStyle(document.querySelector('.r2b-lit')).clipPath"))):
            bad.append((g, way))
    check('BOOK: the light runs to the account that was tapped and stands on it', not bad, bad)
    SERVED['book'] = 250
    pg.evaluate("() => { document.querySelectorAll('.r2b-tabs button')[0].click(); document.querySelector('.r2-bookbox').scrollTop = 300; window.dispatchEvent(new Event('v2:book')); }")
    pg.wait_for_timeout(500)
    got = pg.evaluate("() => [[...document.querySelectorAll('.r2b-tabs button')].every((x, i) => x === window.__tabs[i]), Math.round(document.querySelector('.r2b-tabs button').getBoundingClientRect().top), document.querySelector('.r2-bookbox').scrollTop, document.querySelector('.r2b-body').innerText.includes('$250')]")
    check('BOOK: fresh figures come in under the same buttons, which stay at the top while the book scrolls', got == [True, 51, 300, True], got)
    pg.evaluate("() => { document.querySelector('.r2-bookbox').scrollTop = 0; document.querySelector('.r2b-row').click(); }")
    pg.wait_for_timeout(250)
    one = pg.evaluate("() => [getComputedStyle(document.querySelector('.r2b-tabs')).display, Math.round(document.querySelector('.r2b-top').getBoundingClientRect().top)]")
    pg.go_back()
    pg.wait_for_timeout(350)
    got = pg.evaluate(BOOK_LIGHT)
    check('BOOK: one position has no account buttons, and back brings the same one', one == ['none', 51] and got['on'] == 'ALL' and abs(got['left']) < 0.8, (one, got))
    check('no page error in BOOK', not errs, errs)
    ctx.close()
    b.close()

print('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

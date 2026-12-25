"""R-IV.1566(c)(d)(f), R-IV.1641(b) -- the phone view is the default on phones, and which look that is.

Rules (each has a check): at 768px or narrower the phone view opens with no flag, and since R-IV.1641(b)
it is the new look (phone-r2, #r2) at plain /app, ?phone=v2 and ?phone=next; ?phone=old is the look
before it (phone-v2, #pv2) for that visit only; wider, nothing of either loads; ?phone=classic, the
? sheet's CLASSIC and the old look's Classic link show the classic page for THAT visit only and store
nothing (R-IV.1607(b)), with a way back at the top and the foot; a stored "classic" is ignored and
removed by a plain load; storage that fails reads as "new"; no figure on any screen without a reading;
no Plan screen; BOOK opens the page's own Positions panel and the view steps aside while it is open, and
signed out the password box shows over it; the links are 44px tall.

Run:  python tests/test_r1566_phone_default.py
"""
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


# ── static checks ────────────────────────────────────────────────────────────────────────
html = open(os.path.join(ROOT, 'v2.html'), encoding='utf-8').read()
js = open(os.path.join(ROOT, 'assets', 'phone-v2', 'phone-v2.js'), encoding='utf-8').read()
check('v2.html pins phone-v2.css at ?v=11 and phone-v2.js at ?v=20',
      '/assets/phone-v2/phone-v2.css?v=11' in html and '/assets/phone-v2/phone-v2.js?v=20' in html)
check('the phone script draws no plan card and no book panel',
      'planCard' not in js and 'bookPanel' not in js and 'riskRow' not in js)

LAYOUT = [{'h': 9, 'w': 6, 'x': 0, 'y': 0, 'id': 'regime-band'}, {'h': 14, 'w': 2, 'x': 0, 'y': 21, 'id': 'book'}]


def route(r):
    if '/api/layout' in r.request.url and r.request.method == 'GET':
        return r.fulfill(status=200, content_type='application/json',
                         body=json.dumps({'layout': LAYOUT, 'updated_at': '2026-10-23T15:29:57Z'}))
    return r.fulfill(status=404, content_type='application/json', body='{}')


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        # As production does (backend/main.py serve_frontend): /app is v2.html.
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

SHOWN = "() => { const r = document.getElementById('r2'); return !!r && getComputedStyle(r).display !== 'none'; }"
OLD_SHOWN = "() => { const r = document.getElementById('pv2'); return !!r && getComputedStyle(r).display !== 'none'; }"
NEW_TEXT = "() => { const r = document.getElementById('r2'); return r ? r.innerText : ''; }"
TEXT = "() => { const r = document.getElementById('pv2'); return r ? r.innerText : ''; }"
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && getComputedStyle(e).display !== 'none'
  && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""


def ctx_for(b, w, h, broken_storage=False, signed_out=False):
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w <= 768, has_touch=w <= 768)
    if broken_storage:
        ctx.add_init_script("Object.defineProperty(window, 'localStorage', {get() { throw new Error('denied'); }});")
    ctx.route('**/api/**', route)
    if signed_out:
        ctx.route('**/api/v2/**', lambda r: r.fulfill(status=401, content_type='application/json', body='{}'))
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    return ctx


def visit(ctx, q, seen=None, errs=None):
    pg = ctx.new_page()
    if seen is not None:
        pg.on('request', lambda r: seen.append(r.url))
    if errs is not None:
        pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + 'v2.html' + q, wait_until='domcontentloaded')
    pg.wait_for_timeout(2500)
    return pg


def phone_files(seen):
    return [u for u in seen if '/assets/phone-r2/' in u]


def old_files(seen):
    return [u for u in seen if '/assets/phone-v2/' in u]


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. A phone, no flag, ?phone=v2 (Nick's saved links) and ?phone=next: the new look, nothing invented on it.
    for q in ('', '?phone=v2', '?phone=next'):
        name = 'phone, %s' % (q or 'no flag')
        ctx = ctx_for(b, 390, 844)
        seen, errs = [], []
        pg = visit(ctx, q, seen, errs)
        check(name + ': the new look is shown, and no file of the look before it is fetched',
              pg.evaluate(SHOWN) and not pg.evaluate(OLD_SHOWN) and not old_files(seen)
              and {u.split('?')[0].rsplit('/', 1)[1] for u in phone_files(seen)} == {'phone-r2.css', 'phone-r2.js', 'orbit-latin.woff2'},
              [phone_files(seen), old_files(seen)])
        text = pg.evaluate(NEW_TEXT)
        check(name + ', every read failing: no figure anywhere on it (no digit at all)', not re.search(r'\d', text),
              re.findall(r'.{0,20}\d.{0,20}', text)[:5])
        check(name + ': no MOCK or SAMPLE stamp, no Plan', not re.search(r'MOCK|SAMPLE|PLAN', text.upper()), text[:200])
        check(name + ': the page underneath is inert behind the view',
              pg.evaluate("() => document.querySelector('.v2-page').hasAttribute('inert')"))
        links = pg.evaluate("() => Array.from(document.querySelectorAll('#r2 .r2-nav a')).map(a => a.getAttribute('href'))")
        check(name + ': AGORA, STATER and ABACUS are plain addresses', links == ['/app', '/app/stater', '/app/analytics'], links)
        check(name + ': no page errors', not errs, errs)
        ctx.close()

    # ?book=old: BOOK opens the page's own Positions panel; the view steps aside, and comes back on close.
    # (The new BOOK, the button's screen everywhere else, has its own script: test_r1662_phone_book.py.)
    ctx = ctx_for(b, 390, 844)
    errs = []
    pg = visit(ctx, '?book=old', errs=errs)
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_timeout(1200)
    st = pg.evaluate("() => ({hash: location.hash, ppOpen: document.documentElement.classList.contains('pp-open'),"
                     " panel: !!document.querySelector('.pp-panel.open')})")
    check('new look, BOOK: the address is #positions and the Positions panel is open', st['hash'] == '#positions' and st['ppOpen'] and st['panel'], st)
    check('new look, BOOK: the phone view is hidden while the panel is open', not pg.evaluate(SHOWN))
    pg.go_back()
    pg.wait_for_timeout(1200)
    check('new look: closing the panel brings the phone view back',
          pg.evaluate(SHOWN) and not pg.evaluate("() => document.documentElement.classList.contains('pp-open')"))
    check('new look, BOOK: no page errors', not errs, errs)
    ctx.close()

    # Signed out: Home still opens without asking, and BOOK asks for the password, over everything.
    ON_TOP = """() => { const p = document.getElementById('v2pw'); if (!p) return null; const r = p.getBoundingClientRect();
      return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === p; }"""
    ctx = ctx_for(b, 390, 844, signed_out=True)
    pg = visit(ctx, '?book=old')
    check('signed out: Home opens and asks for nothing', pg.evaluate(SHOWN) and pg.evaluate(ON_TOP) is None)
    pg.click('#r2 [data-r2-book]')
    pg.wait_for_timeout(1500)
    check('signed out, BOOK: the password box is on top and can be tapped', pg.evaluate(ON_TOP) is True, pg.evaluate(ON_TOP))
    ctx.close()

    # The ? sheet's CLASSIC: 44px, beside CLOSE, and it opens the classic page.
    ctx = ctx_for(b, 360, 740)
    pg = visit(ctx, '')
    pg.click('#r2 [data-r2-key]')
    pg.wait_for_timeout(300)
    box = pg.evaluate("""() => { const a = document.querySelector('#r2 .r2-classic').getBoundingClientRect(),
      c = document.querySelector('#r2 [data-r2-close]').getBoundingClientRect();
      return {h: a.height, beside: Math.abs(a.top - c.top) < 1 && a.right <= c.left, inside: c.right <= innerWidth}; }""")
    check('the ? sheet: CLASSIC is 44px tall, beside CLOSE, and both fit', box['h'] >= 44 and box['beside'] and box['inside'], box)
    ver = pg.evaluate("""() => { const v = document.querySelector('#r2 .r2-ver'), k = document.querySelector('#r2 .r2-keybox');
      const c = document.querySelector('#r2 [data-r2-close]').getBoundingClientRect(), r = v.getBoundingClientRect();
      return {text: v.textContent.replace(/\\u202f/g, ' '), size: parseFloat(getComputedStyle(v).fontSize), under: r.top >= c.bottom,
              inside: r.right <= innerWidth && r.bottom <= k.getBoundingClientRect().bottom, scrolls: k.scrollHeight > k.clientHeight}; }""")
    pin = re.search(r'/assets/phone-r2/phone-r2\.js\?v=(\d+)', html).group(1)
    check('the ? sheet (R-IV.1649(c)2): one grey line under the buttons says which copy and when it was loaded',
          re.fullmatch('v' + pin + r', loaded (Sun|Mon|Tue|Wed|Thu|Fri|Sat) (1[0-2]|[1-9]):[0-5]\d (AM|PM)', ver['text']) is not None
          and ver['under'] and ver['size'] >= 11, ver)
    check("the ? sheet: at 360 x 740 Home's fits with that line, nothing scrolls", ver['inside'] and not ver['scrolls'], ver)
    pg.click('#r2 .r2-classic')
    pg.wait_for_timeout(2500)
    check('the ? sheet: CLASSIC opens the classic page, with the bar back at the top',
          pg.url.endswith('?phone=classic') and not pg.evaluate(SHOWN) and pg.evaluate("() => !!document.getElementById('pv2-back-top')"), pg.url)
    ctx.close()

    # 1b. ?phone=old: the look before it, for two weeks, for that visit only.
    ctx = ctx_for(b, 390, 844)
    seen, errs = [], []
    pg = visit(ctx, '?phone=old', seen, errs)
    check('?phone=old: the look before it is shown, and no file of the new one is fetched',
          pg.evaluate(OLD_SHOWN) and not pg.evaluate(SHOWN) and not phone_files(seen), phone_files(seen))
    text = pg.evaluate(TEXT)
    check('?phone=old: nothing says "Not wired yet" (the prior-day card is wired since build 9)',
          text.count('Not wired yet') == 0, text.count('Not wired yet'))
    # R-IV.1597(b)1: Home's foot names the copy ("Phone view 11 · loaded Sun 1:05 AM"). That is the
    # page's identity, not a market figure, so exactly that one line is set aside -- and only
    # in its exact form -- before the no-digit rule is read over everything else.
    ver_re = r'^Phone view \d+ · loaded (Sun|Mon|Tue|Wed|Thu|Fri|Sat) (1[0-2]|[1-9]):[0-5]\d (AM|PM)$'
    ver_lines = [l for l in text.splitlines() if re.match(ver_re, l.strip())]
    check('?phone=old: exactly one version line, in its exact form', len(ver_lines) == 1, ver_lines)
    rest = '\n'.join(l for l in text.splitlines() if not re.match(ver_re, l.strip()))
    check('?phone=old, every read failing: no figure anywhere on the view (no digit at all)', not re.search(r'\d', rest),
          re.findall(r'.{0,20}\d.{0,20}', rest)[:5])
    check('?phone=old: no MOCK or SAMPLE stamp', 'MOCK' not in text and 'SAMPLE' not in text)
    check('?phone=old: no Plan screen or pill', 'PLAN' not in text.upper(), [l for l in text.splitlines() if 'PLAN' in l.upper()])
    check('phone: no text under 12px', not pg.evaluate(SMALL), pg.evaluate(SMALL))
    hgt = pg.evaluate("() => { const a = document.querySelector('#pv2 .pv2-classic'); return a && a.getBoundingClientRect().height; }")
    check('the Classic link is there and at least 44px tall', bool(hgt) and hgt >= 44, hgt)
    check('the page underneath is inert behind the view',
          pg.evaluate("() => document.querySelector('.v2-page').hasAttribute('inert')"))

    # BOOK opens the page's own Positions panel; the view steps aside, and comes back on close.
    pg.click('#pv2 [data-pv2-book]')
    pg.wait_for_timeout(1200)
    st = pg.evaluate("() => ({hash: location.hash, ppOpen: document.documentElement.classList.contains('pp-open'),"
                     " panel: !!document.querySelector('.pp-panel.open')})")
    check('BOOK: the address is #positions and the Positions panel is open', st['hash'] == '#positions' and st['ppOpen'] and st['panel'], st)
    check('BOOK: the phone view is hidden while the panel is open', not pg.evaluate(OLD_SHOWN))
    pg.go_back()
    pg.wait_for_timeout(1200)
    check('closing the panel brings the phone view back',
          pg.evaluate(OLD_SHOWN) and not pg.evaluate("() => document.documentElement.classList.contains('pp-open')"))
    check('?phone=old: no page errors', not errs, errs)
    check('?phone=old stores nothing', pg.evaluate("() => localStorage.getItem('pv2-view')") is None)
    pg2 = visit(ctx, '')
    check('?phone=old is for that visit only: the next plain visit is the new look', pg2.evaluate(SHOWN) and not pg2.evaluate(OLD_SHOWN))
    ctx.close()

    # 2. Wider than 768px, the older desktop: nothing of the view loads. (The new look there: test_r1664_wide_page.py.)
    ctx = ctx_for(b, 1440, 900)
    seen = []
    pg = visit(ctx, '?wide=old', seen)
    check('desktop: no phone file is fetched and no phone view', not phone_files(seen) and not old_files(seen)
          and not pg.evaluate(SHOWN) and not pg.evaluate(OLD_SHOWN), [phone_files(seen), old_files(seen)])
    ctx.close()
    ctx = ctx_for(b, 769, 900)
    seen = []
    pg = visit(ctx, '?wide=old', seen)
    check('769px: nothing of the view loads', not phone_files(seen) and not old_files(seen), [phone_files(seen), old_files(seen)])
    ctx.close()

    # 3. ?phone=mock: the sample figures, stamped, and still no plan.
    ctx = ctx_for(b, 390, 844)
    pg = visit(ctx, '?phone=mock')
    text = pg.evaluate(TEXT)
    check('?phone=mock: the sample figures show, stamped MOCK', 'RANGE / CHOP' in text and 'MOCK' in text)
    check('?phone=mock: still no Plan', 'PLAN' not in text.upper())
    ctx.close()

    # 4. Classic (R-IV.1607(b)): one visit only, nothing stored, and the way back at the top and the foot.
    STORED = "() => localStorage.getItem('pv2-view')"
    TOPBAR = """() => { const a = document.getElementById('pv2-back-top'); if (!a) return null;
      const r = a.getBoundingClientRect(); const first = document.body.firstElementChild === a;
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {href: a.getAttribute('href'), h: r.height, top: r.top, first: first, onTop: hit === a,
              shown: getComputedStyle(a).display !== 'none', text: a.textContent.trim()}; }"""
    ctx = ctx_for(b, 375, 812)
    seen = []
    pg = visit(ctx, '?phone=classic', seen)
    check('?phone=classic: no phone view and no phone file', not pg.evaluate(SHOWN) and not pg.evaluate(OLD_SHOWN)
          and not phone_files(seen) and not old_files(seen), [phone_files(seen), old_files(seen)])
    check('?phone=classic: a "New phone view" link at the foot of the old page',
          pg.evaluate("() => { const a = document.getElementById('pv2-back'); return !!a && a.getAttribute('href') === '/app?phone=v2'; }"))
    tb = pg.evaluate(TOPBAR)
    check('?phone=classic at 375px: the "New phone view" bar is the first thing on the page, 44px+, to /app?phone=v2',
          bool(tb) and tb['first'] and tb['shown'] and tb['onTop'] and tb['h'] >= 44 and tb['top'] <= 1
          and tb['href'] == '/app?phone=v2' and tb['text'] == 'New phone view', tb)
    check('?phone=classic stores nothing', pg.evaluate(STORED) is None, pg.evaluate(STORED))
    pg2 = visit(ctx, '')
    check('the next plain visit is the new view (classic is not remembered)', pg2.evaluate(SHOWN))
    ctx.close()

    # A device that already holds "classic" (Nick's, 12-07): a plain load ignores it and removes it.
    ctx = ctx_for(b, 375, 812)
    ctx.add_init_script("if (!sessionStorage.getItem('seeded')) { localStorage.setItem('pv2-view', 'classic'); sessionStorage.setItem('seeded', '1'); }")
    seen = []
    pg = visit(ctx, '', seen)
    check('classic pre-stored, plain load at 375px: the new view draws', pg.evaluate(SHOWN) and phone_files(seen), phone_files(seen))
    check('classic pre-stored, plain load: the stored key is gone afterwards', pg.evaluate(STORED) is None, pg.evaluate(STORED))
    check('classic pre-stored, plain load: no top bar on the new view', pg.evaluate(TOPBAR) is None)
    ctx.close()

    ctx = ctx_for(b, 390, 844)
    pg3 = visit(ctx, '?phone=v2')
    check('?phone=v2 shows the new view', pg3.evaluate(SHOWN))
    pg4 = visit(ctx, '')
    check('and a plain visit after it is the new view', pg4.evaluate(SHOWN))
    ctx.close()

    ctx = ctx_for(b, 390, 844)
    pg = visit(ctx, '?phone=old')
    pg.click('#pv2 .pv2-classic')
    pg.wait_for_timeout(1500)
    check("the Classic link on the old look's Home shows the classic page with the top bar",
          not pg.evaluate(OLD_SHOWN) and bool(pg.evaluate(TOPBAR)), pg.url)
    pg5 = visit(ctx, '')
    check('after the Classic link, the next plain visit is the new view again', pg5.evaluate(SHOWN))
    ctx.close()

    # The top bar's own link takes him to the new view.
    ctx = ctx_for(b, 375, 812)
    pg = visit(ctx, '?phone=classic')
    with pg.expect_navigation():
        pg.click('#pv2-back-top')
    pg.wait_for_timeout(2500)
    check('tapping the top bar opens the new view', pg.evaluate(SHOWN), pg.url)
    ctx.close()

    # 1280px: nothing of the view, and no bar, even with ?phone=classic or a stored classic.
    ctx = ctx_for(b, 1280, 900)
    ctx.add_init_script("localStorage.setItem('pv2-view', 'classic');")
    for q in ('?wide=old', '?phone=classic', '?phone=peek', '?phone=old'):
        seen = []
        pg = visit(ctx, q, seen)
        check('1280px %r: no phone file, no phone view, no bar at the top or foot' % (q or 'plain'),
              not phone_files(seen) and not old_files(seen) and not pg.evaluate(SHOWN) and not pg.evaluate(OLD_SHOWN) and pg.evaluate(TOPBAR) is None
              and not pg.evaluate("() => !!document.getElementById('pv2-back')"), phone_files(seen))
    ctx.close()

    # 5. Storage that throws reads as "new".
    ctx = ctx_for(b, 390, 844, broken_storage=True)
    errs = []
    pg = visit(ctx, '', errs=errs)
    check('storage that throws: the new view still opens, no page error', pg.evaluate(SHOWN) and not errs, errs)
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

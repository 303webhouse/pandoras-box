"""R-IV.1566(c)(d)(f) -- the phone view is the default on phones; piece 0.

Rules (each has a check): at 768px or narrower the new view opens with no flag; wider, nothing of
it loads; ?phone=classic and the Classic link show the old view for THAT visit only and store
nothing (R-IV.1607(b)), with a way back at the top and the foot; a stored "classic" is ignored and
removed by a plain load; ?phone=v2 / ?phone=mock pick the new view; storage that fails reads as "new"; no
figure on any screen without ?phone=mock; no Plan screen; BOOK opens the page's own Positions panel
and the view steps aside while it is open; no text under 12px; the Classic link is 44px tall.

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
check('v2.html pins phone-v2.css at ?v=11 and phone-v2.js at ?v=17',
      '/assets/phone-v2/phone-v2.css?v=11' in html and '/assets/phone-v2/phone-v2.js?v=17' in html)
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

SHOWN = "() => { const r = document.getElementById('pv2'); return !!r && getComputedStyle(r).display !== 'none'; }"
TEXT = "() => { const r = document.getElementById('pv2'); return r ? r.innerText : ''; }"
SMALL = """() => Array.from(document.querySelectorAll('#pv2 *')).filter(e => e.children.length === 0
  && e.textContent.trim() && getComputedStyle(e).display !== 'none'
  && parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.textContent.trim().slice(0, 30))"""


def ctx_for(b, w, h, broken_storage=False):
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w <= 768, has_touch=w <= 768)
    if broken_storage:
        ctx.add_init_script("Object.defineProperty(window, 'localStorage', {get() { throw new Error('denied'); }});")
    ctx.route('**/api/**', route)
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
    return [u for u in seen if '/assets/phone-v2/' in u]


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. A phone, no flag: the new view, nothing invented on it.
    ctx = ctx_for(b, 390, 844)
    seen, errs = [], []
    pg = visit(ctx, '', seen, errs)
    check('phone, no flag: the new view is shown', pg.evaluate(SHOWN))
    text = pg.evaluate(TEXT)
    check('phone, no flag: nothing says "Not wired yet" (the prior-day card is wired since build 9)',
          text.count('Not wired yet') == 0, text.count('Not wired yet'))
    # R-IV.1597(b)1: Home's foot names the copy ("Phone view 11 · loaded Sun 1:05 AM"). That is the
    # page's identity, not a market figure, so exactly that one line is set aside -- and only
    # in its exact form -- before the no-digit rule is read over everything else.
    ver_re = r'^Phone view \d+ · loaded (Sun|Mon|Tue|Wed|Thu|Fri|Sat) (1[0-2]|[1-9]):[0-5]\d (AM|PM)$'
    ver_lines = [l for l in text.splitlines() if re.match(ver_re, l.strip())]
    check('phone, no flag: exactly one version line, in its exact form', len(ver_lines) == 1, ver_lines)
    rest = '\n'.join(l for l in text.splitlines() if not re.match(ver_re, l.strip()))
    check('phone, no flag, every read failing: no figure anywhere on the view (no digit at all)', not re.search(r'\d', rest),
          re.findall(r'.{0,20}\d.{0,20}', rest)[:5])
    check('phone, no flag: no MOCK or SAMPLE stamp', 'MOCK' not in text and 'SAMPLE' not in text)
    check('phone, no flag: no Plan screen or pill', 'PLAN' not in text.upper(), [l for l in text.splitlines() if 'PLAN' in l.upper()])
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
    check('BOOK: the phone view is hidden while the panel is open', not pg.evaluate(SHOWN))
    pg.go_back()
    pg.wait_for_timeout(1200)
    check('closing the panel brings the phone view back',
          pg.evaluate(SHOWN) and not pg.evaluate("() => document.documentElement.classList.contains('pp-open')"))
    check('phone, no flag: no page errors', not errs, errs)
    ctx.close()

    # 2. Wider than 768px: nothing of the view loads.
    ctx = ctx_for(b, 1440, 900)
    seen = []
    pg = visit(ctx, '', seen)
    check('desktop: no phone-v2 file is fetched and no #pv2', not phone_files(seen) and not pg.evaluate(SHOWN), phone_files(seen))
    ctx.close()
    ctx = ctx_for(b, 769, 900)
    seen = []
    pg = visit(ctx, '', seen)
    check('769px: nothing of the view loads', not phone_files(seen), phone_files(seen))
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
    check('?phone=classic: no new view and no phone-v2 file', not pg.evaluate(SHOWN) and not phone_files(seen), phone_files(seen))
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
    pg = visit(ctx, '')
    pg.click('#pv2 .pv2-classic')
    pg.wait_for_timeout(1500)
    check('the Classic link on Home shows the old page with the top bar',
          not pg.evaluate(SHOWN) and bool(pg.evaluate(TOPBAR)), pg.url)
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
    for q in ('', '?phone=classic', '?phone=peek'):
        seen = []
        pg = visit(ctx, q, seen)
        check('1280px %r: no phone-v2 file, no #pv2, no bar at the top or foot' % (q or 'plain'),
              not phone_files(seen) and not pg.evaluate(SHOWN) and pg.evaluate(TOPBAR) is None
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

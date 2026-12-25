"""R-IV.1544 -- a width change must never save, or disturb, the Agora layout.

THE FAULT (on 00bf7086): the grid dropped to one column at 768px or narrower. Coming back to twelve
it restored widths but not positions, raised a 'change', and the page saved that over the one layout
row. A phone turned sideways did it, and so did a desktop window narrowed and widened again.

Run:  python tests/test_r1544_layout_narrow_widen.py

Local server on 127.0.0.1, every /api call intercepted. The layout is the SHAPE of a saved row (tile
ids and grid positions only; nothing about the book). Checks 4 and 5 state what main did BEFORE the
fix and passed there, so they pin "the same as before" without needing the old tree.
"""
import json
import os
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
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:600] if x and not c else ''))
    if not c:
        fails.append(n)


def n_(i, x, y, w, h):
    return {'id': i, 'x': x, 'y': y, 'w': w, 'h': h}


LAYOUT = [
    n_('regime-band', 0, 0, 6, 9), n_('regime-strategy', 6, 0, 3, 9), n_('index', 0, 9, 6, 3), n_('usd', 6, 9, 3, 3),
    n_('movers-tape', 0, 12, 12, 2), n_('divergence', 0, 14, 2, 7), n_('crowd', 2, 14, 2, 7), n_('breadth', 4, 14, 3, 7),
    n_('kairos', 7, 14, 2, 14), n_('river', 9, 14, 3, 21), n_('book', 0, 21, 2, 14), n_('fear', 2, 21, 2, 8),
    n_('themes', 4, 21, 3, 8), n_('event-strip', 2, 29, 7, 6),
]
IDS = [t['id'] for t in LAYOUT]
WANT = {t['id']: [t['x'], t['y'], t['w'], t['h']] for t in LAYOUT}
# An OLDER row that does not name four newer tiles. At one column their widths were forgotten, so
# the save wrote them one column wide.
NEWER = ('regime-strategy', 'crowd', 'fear', 'event-strip')
OLDER = [t for t in LAYOUT if t['id'] not in NEWER]

# The phone stack as main drew it before the fix (MOBILE_ORDER over the tiles on the page).
PHONE_ORDER = ['regime-band', 'regime-strategy', 'movers-tape', 'kairos', 'book', 'river', 'event-strip',
               'fear', 'crowd', 'themes', 'divergence', 'breadth', 'index', 'usd']

STATE = {'layout': LAYOUT, 'posts': []}


def route(r):
    u = r.request.url
    if '/api/layout' in u:
        if r.request.method == 'POST':
            STATE['posts'].append(r.request.post_data or '')
            return r.fulfill(status=200, content_type='application/json', body='{"ok":true}')
        return r.fulfill(status=200, content_type='application/json',
                         body=json.dumps({'layout': STATE['layout'], 'updated_at': '2026-10-23T15:29:57Z'}))
    return r.fulfill(status=404, content_type='application/json', body='{}')


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        return os.path.join(ROOT, p.split('?')[0].lstrip('/') or 'v2.html')


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

NODES = """(ids) => Object.fromEntries(ids.map((id) => { const e = document.querySelector('#v2Grid > [gs-id="' + id + '"]');
  const n = e && e.gridstackNode; return [id, n ? [n.x, n.y, n.w, n.h] : null]; }))"""
RECTS = """(ids) => { const g = document.getElementById('v2Grid').getBoundingClientRect();
  return Object.fromEntries(ids.map((id) => { const r = document.querySelector('#v2Grid > [gs-id="' + id + '"]')
  .getBoundingClientRect(); return [id, [Math.round(r.left - g.left), Math.round(r.top - g.top), Math.round(r.width),
  Math.round(r.height)]]; })); }"""
MODE = """() => ({ column: document.getElementById('v2Grid').gridstack.getColumn(),
  locked: !!document.getElementById('v2Grid').gridstack.opts.staticGrid,
  mobileClass: document.body.classList.contains('is-mobile-grid'),
  status: document.getElementById('layoutStatus').textContent })"""
ORDER = """(ids) => ids.map((id) => [id, document.querySelector('#v2Grid > [gs-id="' + id + '"]').getBoundingClientRect()])
  .sort((a, b) => a[1].top - b[1].top).map((x) => x[0])"""


def page(b, w, h, layout, q=''):
    STATE['layout'], STATE['posts'] = layout, []
    ctx = b.new_context(viewport={'width': w, 'height': h})
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)) if 'tradingview' not in (getattr(e, 'stack', '') or '').lower() else None)
    ctx.route('**/api/**', route)
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    ctx.route('https://www.youtube-nocookie.com/**', lambda r: r.fulfill(status=200, content_type='text/html', body='stub'))
    pg.goto(BASE + 'v2.html' + q + ('&' if q else '?') + 'wide=old', wait_until='domcontentloaded')
    pg.wait_for_timeout(3000)
    return pg, ctx, errs


def resize(pg, w, h):
    pg.set_viewport_size({'width': w, 'height': h})
    pg.wait_for_timeout(2000)          # past v2.js's 800ms save debounce


def moved(now, want):
    return {k: {'now': now.get(k), 'want': want[k]} for k in want if now.get(k) != want[k]}


with sync_playwright() as p:
    ENGINE = os.environ.get('ENGINE', 'chromium')
    say('engine: ' + ENGINE)
    b = getattr(p, ENGINE).launch()

    # 5. At desktop width every tile sits where it did before the fix.
    pg, ctx, errs = page(b, 1280, 900, LAYOUT)
    start = pg.evaluate(NODES, IDS)
    check('5 desktop 1280: every tile sits where the saved row puts it', not moved(start, WANT), moved(start, WANT))
    m = pg.evaluate(MODE)
    check('5 desktop 1280: twelve columns, unlocked', m['column'] == 12 and not m['locked'] and not m['mobileClass'], m)
    check('5 desktop 1280: nothing saved by loading', not STATE['posts'], len(STATE['posts']))
    rects = pg.evaluate(RECTS, IDS)

    # 1. Wide, narrowed, widened again.
    resize(pg, 700, 900)
    m = pg.evaluate(MODE)
    check('1 narrowed to 700: the board is locked', m['locked'] and m['mobileClass'], m)
    resize(pg, 1280, 900)
    check('1 wide-narrow-wide: no POST /api/layout', not STATE['posts'], STATE['posts'][:1])
    now = pg.evaluate(NODES, IDS)
    check('1 wide-narrow-wide: every tile where it began', not moved(now, start), moved(now, start))
    after = pg.evaluate(RECTS, IDS)
    check('1 wide-narrow-wide: and drawn where it was', not moved(after, rects), moved(after, rects))
    m = pg.evaluate(MODE)
    check('1 wide again: unlocked, and no longer saying it is locked',
          not m['locked'] and not m['mobileClass'] and 'locked' not in m['status'], m)
    check('1 no page errors', not errs, errs)
    ctx.close()

    # 2. Loaded narrow, then widened (a phone turned sideways).
    pg, ctx, errs = page(b, 390, 844, LAYOUT)
    resize(pg, 1280, 900)
    check('2 narrow-then-wide: no POST /api/layout', not STATE['posts'], STATE['posts'][:1])
    now = pg.evaluate(NODES, IDS)
    check('2 narrow-then-wide: every tile where the saved row puts it', not moved(now, WANT), moved(now, WANT))
    m = pg.evaluate(MODE)
    check('2 narrow-then-wide: unlocked', not m['locked'] and not m['mobileClass'], m)
    check('2 no page errors', not errs, errs)
    ctx.close()

    # 2b. The older row: the tiles it does not name must not come back one column wide.
    pg, ctx, errs = page(b, 390, 844, OLDER)
    resize(pg, 1280, 900)
    check('2b older row, narrow-then-wide: no POST /api/layout', not STATE['posts'], STATE['posts'][:1])
    now = pg.evaluate(NODES, IDS)
    thin = {k: v for k, v in now.items() if not v or v[2] < 2}
    check('2b older row: no tile left one column wide', not thin, thin)
    ctx.close()

    # 3. A tile moved BY HAND is still saved, once. The TV tile is off here so that the top-right
    # square is free and the dragged tile (USD, three columns to the right) collides with nothing.
    pg, ctx, errs = page(b, 1280, 900, LAYOUT, '?tv=off')
    grip = pg.locator('#v2Grid > [gs-id="usd"] .tile-grip').first
    grip.scroll_into_view_if_needed()
    pg.wait_for_timeout(300)
    box = grip.bounding_box()
    col = pg.evaluate("() => document.getElementById('v2Grid').getBoundingClientRect().width / 12")
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(x + 3 * col, y, steps=20)
    pg.mouse.up()
    pg.wait_for_timeout(2500)
    now = pg.evaluate(NODES, IDS)
    check('3 by hand: the dragged tile moved', now['usd'] and now['usd'][0] != WANT['usd'][0], now['usd'])
    check('3 by hand: saved exactly once', len(STATE['posts']) == 1, len(STATE['posts']))
    sent = {t.get('id'): t for t in json.loads(STATE['posts'][-1])['layout']} if STATE['posts'] else {}
    check('3 by hand: the save carries the new position',
          sent.get('usd', {}).get('x') == (now['usd'] or [None])[0], sent.get('usd'))
    check('3 no page errors', not errs, errs)
    ctx.close()

    # 4. At 390px the tiles stack as before, full width -- on the classic page: since build 32
    # (R-IV.1635(f)1) the desktop under the phone view does not start at phone width.
    pg, ctx, errs = page(b, 390, 844, LAYOUT, '?phone=classic')
    order = pg.evaluate(ORDER, IDS)
    check('4 phone 390: the stack order is unchanged', order == PHONE_ORDER, order)
    r = pg.evaluate(RECTS, IDS)
    widths = sorted(set(v[2] for v in r.values()))
    check('4 phone 390: every tile is the full width of the grid', len(widths) == 1 and widths[0] > 340, widths)
    m = pg.evaluate(MODE)
    check('4 phone 390: locked', m['locked'] and m['mobileClass'], m)
    check('4 phone 390: nothing saved', not STATE['posts'], len(STATE['posts']))
    check('4 no page errors', not errs, errs)
    ctx.close()
    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

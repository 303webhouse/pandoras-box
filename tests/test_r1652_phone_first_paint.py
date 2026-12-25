"""R-IV.1652 -- the phone's first picture waits for nobody else.

Each rule has a check: with every outside site silent (fonts, chart library, grid library) the new
look still draws Home's numbers; Home is asked for once at opening and before the desktop's script
has run; the desktop's stylesheets apply after the first answer, good or bad, and at once on a link
that opens BOOK; a look that cannot load leaves the old page showing; wide windows and the old views
load as before and ask for nothing of the new look.

Run:  python tests/test_r1652_phone_first_paint.py
"""
import http.server
import json
import os
import socketserver
import sys
import threading
import time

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


NOW = '2026-12-23T15:20:00+00:00'  # made-up numbers, a Wednesday morning


def tile(key, last, pct):
    return {'state': 'ok', 'key': key, 'last': last, 'pct': pct, 'ud': 0.8, 'as_of': NOW}


HOME = {'state': 'ok', 'built_at': NOW, 'session': 'regular', 'last_session': '2026-12-22',
        'header': {'index_as_of': NOW}, 'calls': {}, 'next': {}, 'kill_switch': {'active': False},
        'tiles': [tile('spx', 123.45, 0.51), tile('ndx', 234.56, 0.62), tile('rut', 98.76, -0.21)]}


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d' % srv.server_address[1]

HAS_ROOT = "() => !!document.querySelector('#r2 .r2-tile')"
FRAME = "() => { const r = document.getElementById('r2'); return !!r && getComputedStyle(r).display !== 'none'; }"
MEDIA = "() => [...document.querySelectorAll('link[data-desk]')].map(l => l.media)"
BODY_SEEN = "() => getComputedStyle(document.querySelector('.v2-page')).visibility === 'visible'"
UNDER = "() => document.documentElement.classList.contains('pv2-wait')"


def open_page(b, q, w=390, h=844, home=HOME, status=200, silent=True, block=(), seen=None):
    """One page. `silent`: outside sites take the request and never answer."""
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w <= 768, has_touch=w <= 768)
    waiting = []

    def handle(r):
        u = r.request.url
        if seen is not None:
            seen.append((time.monotonic(), u))
        if not u.startswith(BASE):
            if silent:
                return waiting.append(r)  # taken, and never answered while the page is open
            return r.fulfill(status=200, content_type='text/css' if 'css' in u else 'application/javascript', body='')
        if any(x in u for x in block):
            return r.fulfill(status=404, body='')
        if '/api/phone/home' in u:
            return r.fulfill(status=status, content_type='application/json', body=json.dumps(home))
        if '/api/' in u or 'stable_digest' in u:
            return r.fulfill(status=404, content_type='application/json', body='{}')
        return r.continue_()

    ctx.route('**/*', handle)
    pg = ctx.new_page()
    pg.waiting = waiting
    pg.errs = []
    pg.on('pageerror', lambda e: pg.errs.append(str(e)))
    pg.goto(BASE + '/app' + q, wait_until='commit')
    return ctx, pg


def close(ctx, pg):
    for r in pg.waiting:
        try:
            r.abort()
        except Exception:
            pass
    ctx.close()


def wait(pg, js, ms):
    try:
        pg.wait_for_function(js, timeout=ms)
        return True
    except Exception:
        return False


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. Every outside site silent: the numbers come all the same.
    seen = []
    ctx, pg = open_page(b, '', seen=seen)
    check('phone, outside sites silent: Home draws within 4 seconds',
          wait(pg, "() => /123[.]45/.test((document.getElementById('r2') || {}).innerText || '')", 4000))
    check('phone, outside sites silent: the look is what shows', pg.evaluate(FRAME))
    check('the desktop styles apply after the first answer', wait(pg, "() => [...document.querySelectorAll('link[data-desk]')].every(l => l.media === 'all')", 3000),
          pg.evaluate(MEDIA))
    check('and the page is no longer held', not pg.evaluate(UNDER))
    asked = [u for _, u in seen if '/api/phone/home' in u]
    check('Home is asked for once at opening', len(asked) == 1, len(asked))
    order = [u for _, u in seen if u.startswith(BASE)]
    first_api = next(i for i, u in enumerate(order) if '/api/' in u)
    check('Home is the first thing asked of the hub', '/api/phone/home' in order[first_api], order[first_api])
    check('no page errors', not pg.errs, pg.errs)
    close(ctx, pg)

    # 2. A bad first answer does not keep the page, or a sign-in window, hidden.
    for name, home, status in (('an error', {}, 500), ('signed out', {}, 401), ('still warming', {'state': 'warming'}, 200)):
        ctx, pg = open_page(b, '', home=home, status=status, silent=False)
        check('first answer is %s: the desktop styles still apply' % name,
              wait(pg, "() => [...document.querySelectorAll('link[data-desk]')].every(l => l.media === 'all')", 4000), pg.evaluate(MEDIA))
        check('first answer is %s: nothing stays held' % name, not pg.evaluate(UNDER))
        close(ctx, pg)

    # 3. The look cannot load: the old page shows.
    ctx, pg = open_page(b, '', silent=False, block=('/phone-r2/phone-r2.js',))
    check('the look cannot load: the old page shows within 9 seconds', wait(pg, BODY_SEEN, 9500))
    close(ctx, pg)

    # 4. A link that opens BOOK is styled at once.
    ctx, pg = open_page(b, '#positions', silent=False)
    check('a link to BOOK: the panel opens', wait(pg, "() => !!document.querySelector('.pp-panel.open')", 5000))
    check('a link to BOOK: with its styles', pg.evaluate("() => getComputedStyle(document.querySelector('.pp-panel')).position") == 'fixed')
    close(ctx, pg)

    # 5. Classic and the look before this one: shown, styled, nothing of the new look.
    for q in ('?phone=classic', '?phone=old'):
        seen = []
        ctx, pg = open_page(b, q, silent=False, seen=seen)
        check(q + ': not held after the page has loaded', wait(pg, "() => document.readyState === 'complete' && !document.documentElement.classList.contains('pv2-wait')", 5000))
        check(q + ': the desktop styles apply', set(pg.evaluate(MEDIA)) == {'all'}, pg.evaluate(MEDIA))
        # The look before this one reads Home itself, once, from its own script: never the head's early ask.
        homes = [i for i, (_, u) in enumerate(seen) if '/api/phone/home' in u]
        own = [i for i, (_, u) in enumerate(seen) if '/phone-v2/phone-v2.js' in u]
        check(q + ': nothing of the new look is asked for', not [u for _, u in seen if '/phone-r2/' in u]
              and (homes == [] if 'classic' in q else len(homes) <= 1 and all(i > own[0] for i in homes)), [homes, own])
        check(q + ': the head asked for no first answer', pg.evaluate("() => window.pv2FirstHome === undefined"))
        close(ctx, pg)

    # 6. A wide window, the older desktop: as before.
    seen = []
    ctx, pg = open_page(b, '?wide=old', w=1440, h=900, silent=False, seen=seen)
    pg.wait_for_load_state('domcontentloaded')
    check('wide: the desktop styles apply and nothing is held', set(pg.evaluate(MEDIA)) == {'all'} and not pg.evaluate(UNDER))
    pg.wait_for_timeout(1500)
    check('wide: nothing of the phone is asked for', not [u for _, u in seen if '/phone-r2/' in u or '/api/phone/' in u])
    close(ctx, pg)
    b.close()

say('FAILED %d: %s' % (len(fails), fails) if fails else 'ALL PASS')
sys.exit(1 if fails else 0)

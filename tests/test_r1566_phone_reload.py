"""R-IV.1584(b) -- the phone view picks up a new version by itself.

Rules (each has a check):
  1. pins unchanged: coming back from the background reads /app's pins, and nothing happens;
  2. pins changed while the view was in the background: it reloads at once, once;
  3. no loop: the same changed pins seen again after that reload do NOT reload a second time --
     the "New version, tap to load" bar shows instead;
  4. pins changed while he is looking at it: no reload, the bar shows, and a tap reloads; the
     open-page check runs at most once every five minutes (none at two minutes, one by five).

Run:  python tests/test_r1566_phone_reload.py
"""
import os
import re
import sys
import threading
import http.server
import socketserver

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
HTML = open(os.path.join(ROOT, 'v2.html'), encoding='utf-8').read()
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:300] if x and not c else ''))
    if not c:
        fails.append(n)


def bumped(html):
    """The same page with the phone script's pin one higher: what the server serves after a push."""
    return re.sub(r'(phone-v2\.js\?v=)(\d+)', lambda m: m.group(1) + str(int(m.group(2)) + 1), html, count=1)


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

AWAY_AND_BACK = """() => {
  const set = (h) => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => h });
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => h ? 'hidden' : 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  };
  set(true); set(false);
}"""
BAR = "() => { const b = document.querySelector('#pv2 .pv2-newver'); return b ? [b.innerText, b.getBoundingClientRect().height] : null; }"


def load(b, serve_new, clock=False):
    ctx = b.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    seen = {'app': 0}

    def app(r):
        seen['app'] += 1
        r.fulfill(status=200, content_type='text/html', body=bumped(HTML) if serve_new else HTML)
    ctx.route(re.compile(r'.*/app$'), app)
    ctx.route('**/api/**', lambda r: r.fulfill(status=404, content_type='application/json', body='{}'))
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    loads = []
    errs = []
    pg.on('load', lambda *_: loads.append(1))
    pg.on('pageerror', lambda e: errs.append(str(e)))
    if clock:
        pg.clock.install()
    pg.goto(BASE + 'v2.html', wait_until='load')
    pg.wait_for_timeout(1500)
    return ctx, pg, seen, loads, errs


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. Unchanged pins.
    ctx, pg, seen, loads, errs = load(b, serve_new=False)
    pg.evaluate("() => { window.__mark = 1; }")
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(1500)
    check('unchanged: coming back reads /app once', seen['app'] == 1, seen)
    check('unchanged: no reload, no bar', pg.evaluate("() => window.__mark") == 1 and len(loads) == 1
          and pg.evaluate(BAR) is None, [loads, pg.evaluate(BAR)])
    check('unchanged: no page errors', not errs, errs)
    ctx.close()

    # 2. Changed while in the background: one reload, at once.
    ctx, pg, seen, loads, errs = load(b, serve_new=True)
    pg.evaluate("() => { window.__mark = 1; }")
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(2500)
    check('changed in the background: the page reloaded', len(loads) == 2 and pg.evaluate("() => window.__mark") is None, loads)
    stored = pg.evaluate("() => sessionStorage.getItem('pv2-reloaded-for')")
    check('changed in the background: the reload is recorded against the new pins', bool(stored) and stored.count('|') == 2, stored)

    # 3. The page that reloaded still carries the old pins (the server is the same), and the
    #    server still says new: no second reload, the bar instead.
    pg.evaluate("() => { window.__mark = 2; }")
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(2500)
    check('no loop: the same new pins do not reload a second time', len(loads) == 2 and pg.evaluate("() => window.__mark") == 2, loads)
    bar = pg.evaluate(BAR)
    check('no loop: the bar shows instead', bar is not None and bar[0] == 'New version, tap to load', bar)
    check('background: no page errors', not errs, errs)
    ctx.close()

    # 4. Changed while he is looking at it: the five-minute check shows the bar; a tap reloads.
    ctx, pg, seen, loads, errs = load(b, serve_new=True, clock=True)
    pg.evaluate("() => { window.__mark = 1; }")
    pg.clock.run_for('02:00')
    pg.wait_for_timeout(300)
    check('open page: no check before five minutes', seen['app'] == 0, seen)
    pg.clock.run_for('03:30')
    pg.wait_for_timeout(1500)
    check('open page: one check by five minutes', seen['app'] == 1, seen)
    bar = pg.evaluate(BAR)
    check('open page: no reload while he looks, the bar instead',
          len(loads) == 1 and pg.evaluate("() => window.__mark") == 1 and bar is not None and bar[0] == 'New version, tap to load',
          [loads, bar])
    check('the bar is a 44px target', bar is not None and bar[1] >= 44, bar)
    pg.click('#pv2 .pv2-newver')
    pg.wait_for_timeout(1500)
    check('a tap on the bar reloads', len(loads) == 2, loads)
    check('open page: no page errors', not errs, errs)
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

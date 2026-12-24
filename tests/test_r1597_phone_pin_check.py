"""R-IV.1597(b) -- the phone view learns it is old from the PAGE, and says which copy it is.

On 12-05 Nick's installed home-screen app showed "Not wired yet" from a copy older than pin 7.
The pin check then lived inside phone-v2.js, so an old copy had no way to learn it was old, and
Android resumes the page an installed app kept in memory without asking the server. The check
now lives in v2.html's own inline block and runs on every load. Each rule has a check:

  1. pins unchanged: the load and a return from the background each read /app, and nothing
     happens;
  2. an OLD PAGE AT LOAD (Nick's case): it navigates to /app with a changing query value at
     once, and the fresh page it gets stops there;
  3. no loop: if that navigation still hands back the old page, it does not navigate again --
     the "New version, tap to load" bar shows instead;
  4. a page restored from memory (pageshow, persisted) checks; an ordinary pageshow does not
     add a second check;
  5. coming back from the background (visibilitychange) checks;
  6. while he looks at it: at most one check in five minutes, the bar (a 48px target), never
     a reload; a tap navigates fresh;
  7. wide screens and the mock view never check;
  8. Home's foot says "Phone view <pin> · loaded <day> <h:mm AM/PM>", and Reload navigates to
     /app with a query value that changes on every tap.

Run:  python tests/test_r1597_phone_pin_check.py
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
JS_PIN = re.search(r'phone-v2\.js\?v=(\d+)', HTML).group(1)
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:300] if x and not c else ''))
    if not c:
        fails.append(n)


def bumped(html):
    """The same page with the phone script's pin one higher: what the server serves after a push."""
    return re.sub(r'(phone-v2\.js\?v=)(\d+)', lambda m: m.group(1) + str(int(m.group(2)) + 1), html)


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
RESTORED = "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))"
ORDINARY_SHOW = "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: false }))"
BAR = "() => { const b = document.querySelector('.pv2-newver'); return b ? [b.innerText, b.getBoundingClientRect().height] : null; }"


def load(b, *, serve='old', nav=None, width=390, clock=False, query=''):
    """serve: what /app's pin-check answers ('old' = this page, 'new' = pin bumped).
       nav:   what a NAVIGATION to /app?... answers (default: the same as serve)."""
    mobile = width <= 768
    ctx = b.new_context(viewport={'width': width, 'height': 844 if mobile else 900},
                        is_mobile=mobile, has_touch=mobile)
    st = {'serve': serve, 'nav': nav, 'pin_checks': 0, 'navs': [], 'heals': []}

    def app(r):
        url = r.request.url
        if 'pin-check=' in url:
            st['pin_checks'] += 1
            which = st['serve']
        elif not r.request.is_navigation_request():
            # R-IV.1605(d): the page's one-time re-fetch of the bare addresses. A fetch, not a
            # navigation; tests/test_r1605_page_heal.py checks it.
            st['heals'].append(url)
            which = st['serve']
        else:
            st['navs'].append(url)
            which = st['nav'] or st['serve']
        r.fulfill(status=200, content_type='text/html', body=bumped(HTML) if which == 'new' else HTML,
                  headers={'Cache-Control': 'no-cache'})
    ctx.route(re.compile(r'.*/app(\?.*)?$'), app)
    ctx.route('**/api/**', lambda r: r.fulfill(status=404, content_type='application/json', body='{}'))
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    loads, errs = [], []
    pg.on('load', lambda *_: loads.append(1))
    pg.on('pageerror', lambda e: errs.append(str(e)))
    if clock:
        pg.clock.install()
    pg.goto(BASE + 'v2.html' + query, wait_until='load')
    pg.wait_for_timeout(1500)
    return ctx, pg, st, loads, errs


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. Unchanged pins.
    ctx, pg, st, loads, errs = load(b)
    pins = pg.evaluate("() => window.pv2PinsLoaded")
    # Seven pins since R-IV.1662: v2.js, phone-v2.js, phone-v2.css, phone-r2.js, phone-r2.css, and BOOK's two.
    check('the page read its own seven pins', bool(pins) and pins.count('|') == 6 and pins.split('|')[1] == JS_PIN, pins)
    check('unchanged: the load reads /app once', st['pin_checks'] == 1, st)
    pg.evaluate("() => { window.__mark = 1; }")
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(1200)
    check('unchanged: coming back reads /app again', st['pin_checks'] == 2, st)
    check('unchanged: no navigation, no bar', pg.evaluate("() => window.__mark") == 1 and len(loads) == 1
          and not st['navs'] and pg.evaluate(BAR) is None, [loads, st['navs'], pg.evaluate(BAR)])
    check('unchanged: no page errors', not errs, errs)
    ctx.close()

    # 2. An old page at load: one fresh navigation, and the fresh page stops there.
    ctx, pg, st, loads, errs = load(b, serve='new')
    pg.wait_for_timeout(1500)
    check('old at load: it navigated once, to /app with a fresh value',
          len(st['navs']) == 1 and re.search(r'/app\?fresh=[0-9a-z]+$', st['navs'][0]) is not None, st['navs'])
    # The old page navigates away before its own load event, so only the fresh page's load is
    # seen: the measure is the navigation count, which must stay at one.
    check('old at load: the fresh page loaded and did not navigate again', len(st['navs']) == 1 and len(loads) == 1, [st['navs'], loads])
    check('old at load: the fresh page carries the new pin',
          pg.evaluate("() => window.pv2PinsLoaded").split('|')[1] == str(int(JS_PIN) + 1), pg.evaluate("() => window.pv2PinsLoaded"))
    check('old at load: no bar on the fresh page', pg.evaluate(BAR) is None, pg.evaluate(BAR))
    stored = pg.evaluate("() => sessionStorage.getItem('pv2-reloaded-for')")
    check('old at load: the reload is recorded against the new pins', bool(stored) and stored.count('|') == 6, stored)
    check('old at load: no page errors', not errs, errs)
    ctx.close()

    # 3. No loop: the navigation still hands back the old page (a cache in between).
    ctx, pg, st, loads, errs = load(b, serve='new', nav='old')
    pg.wait_for_timeout(2000)
    check('no loop: exactly one automatic navigation', len(st['navs']) == 1 and len(loads) == 1, [st['navs'], loads])
    bar = pg.evaluate(BAR)
    check('no loop: the bar shows instead', bar is not None and bar[0] == 'New version, tap to load', bar)
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(1200)
    check('no loop: coming back does not navigate again either', len(st['navs']) == 1 and len(loads) == 1, [st['navs'], loads])
    check('no loop: still one bar', pg.evaluate("() => document.querySelectorAll('.pv2-newver').length") == 1)
    check('no loop: no page errors', not errs, errs)
    ctx.close()

    # 4. Restored from memory.
    ctx, pg, st, loads, errs = load(b)
    pg.evaluate(ORDINARY_SHOW)
    pg.wait_for_timeout(800)
    check('restored: an ordinary pageshow adds no check', st['pin_checks'] == 1, st)
    st['serve'] = 'new'
    pg.evaluate(RESTORED)
    pg.wait_for_timeout(2000)
    check('restored: a persisted pageshow checks and navigates fresh',
          st['pin_checks'] >= 2 and len(st['navs']) == 1 and 'fresh=' in st['navs'][0] and len(loads) == 2, [st, loads])
    check('restored: no page errors', not errs, errs)
    ctx.close()

    # 5. Back from the background.
    ctx, pg, st, loads, errs = load(b)
    st['serve'] = 'new'
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(2000)
    check('background: coming back checks and navigates fresh',
          len(st['navs']) == 1 and 'fresh=' in st['navs'][0] and len(loads) == 2, [st, loads])
    check('background: no page errors', not errs, errs)
    ctx.close()

    # 6. While he looks at it.
    ctx, pg, st, loads, errs = load(b, clock=True)
    st['serve'] = 'new'
    pg.evaluate("() => { window.__mark = 1; }")
    pg.clock.run_for('02:00')
    pg.wait_for_timeout(300)
    check('open page: no check in the first two minutes', st['pin_checks'] == 1, st)
    pg.clock.run_for('04:30')
    pg.wait_for_timeout(1500)
    check('open page: one check by six minutes, not more', st['pin_checks'] == 2, st)
    bar = pg.evaluate(BAR)
    check('open page: no navigation while he looks, the bar instead',
          not st['navs'] and pg.evaluate("() => window.__mark") == 1 and bar is not None
          and bar[0] == 'New version, tap to load', [st['navs'], bar])
    check('open page: the bar is a 48px target', bar is not None and bar[1] >= 48, bar)
    pg.click('.pv2-newver')
    pg.wait_for_timeout(1500)
    check('open page: a tap navigates fresh', len(st['navs']) == 1 and 'fresh=' in st['navs'][0] and len(loads) == 2, [st['navs'], loads])
    check('open page: no page errors', not errs, errs)
    ctx.close()

    # 7. Wide screens and the mock view never check.
    ctx, pg, st, loads, errs = load(b, serve='new', width=1280)
    check('wide: no check, no navigation', st['pin_checks'] == 0 and not st['navs'] and len(loads) == 1, [st, loads])
    pg.evaluate(AWAY_AND_BACK)
    pg.wait_for_timeout(800)
    check('wide: coming back does not check either', st['pin_checks'] == 0, st)
    ctx.close()
    ctx, pg, st, loads, errs = load(b, serve='new', query='?phone=mock')
    check('mock: no check, no navigation', st['pin_checks'] == 0 and not st['navs'] and len(loads) == 1, [st, loads])
    ctx.close()

    # 8. Home's foot: which copy, and Reload -- on the look before R-IV.1641(b)'s default, which has one.
    ctx, pg, st, loads, errs = load(b, query='?phone=old')
    ver = pg.evaluate("() => { const v = document.querySelector('#pv2 .pv2-ver'); return v && v.textContent; }")
    want = pg.evaluate("""() => { const d = new Date(window.pv2LoadedAt), h = d.getHours(), m = d.getMinutes();
      return ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][d.getDay()] + ' ' + ((h % 12) || 12) + ':'
        + (m < 10 ? '0' : '') + m + ' ' + (h < 12 ? 'AM' : 'PM'); }""")
    check('version line: "Phone view <pin> · loaded <day> <h:mm AM/PM>"',
          ver == 'Phone view %s · loaded %s' % (JS_PIN, want), [ver, want])
    check('version line: plain words', ver is not None and re.fullmatch(
        r'Phone view \d+ · loaded (Sun|Mon|Tue|Wed|Thu|Fri|Sat) (1[0-2]|[1-9]):[0-5]\d (AM|PM)', ver) is not None, ver)
    near = pg.evaluate("""() => { const c = document.querySelector('#pv2 .pv2-classic'), v = document.querySelector('#pv2 .pv2-ver'),
      r = document.querySelector('#pv2 .pv2-reload');
      return !!(c && v && r && c.parentNode === v.parentNode && v.parentNode === r.parentNode); }""")
    check('version line and Reload sit beside Classic view', near)
    hgt = pg.evaluate("() => { const r = document.querySelector('#pv2 .pv2-reload'); return r && r.getBoundingClientRect().height; }")
    check('Reload is a 44px target', hgt is not None and hgt >= 44, hgt)
    pg.evaluate("() => document.querySelector('#pv2 .pv2-reload').scrollIntoView()")
    pg.click('#pv2 .pv2-reload')
    pg.wait_for_timeout(1500)
    check('Reload navigates to /app with a fresh value', len(st['navs']) == 1 and 'fresh=' in st['navs'][0] and len(loads) == 2, [st['navs'], loads])
    pg.wait_for_timeout(50)
    pg.evaluate("() => document.querySelector('#pv2 .pv2-reload').scrollIntoView()")
    pg.click('#pv2 .pv2-reload')
    pg.wait_for_timeout(1500)
    f = [re.search(r'fresh=([0-9a-z]+)', u).group(1) for u in st['navs'] if 'fresh=' in u]
    check('a second Reload sends a different value, and only one fresh= in the address',
          len(f) == 2 and f[0] != f[1] and all(u.count('fresh=') == 1 for u in st['navs']), st['navs'])
    check('Reload: no page errors', not errs, errs)
    ctx.close()

    b.close()

say('')
say('%d checks failed' % len(fails))
for f_ in fails:
    say('  - ' + f_)
sys.exit(1 if fails else 0)

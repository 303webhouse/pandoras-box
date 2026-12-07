"""R-IV.1605(d), (g)6 -- a fresh page throws out what the browser stored under the bare addresses.

On 12-07 Nick's installed phone app still opened the page of Thu 12-03 (phone script pin 4). Once
per load, after the load event, v2.html now re-fetches '/app', '/app/v2' and '/app?phone=v2' with
cache 'reload' and same-origin credentials, throwing the bodies away. Each rule has a check:

  1. at phone width: exactly those three fetches, each with cache 'reload' and credentials
     'same-origin', made once the load event has fired, and none of them a navigation;
  2. once per load: a second load event, a return from the background, a restored pageshow and
     a minute's wait add none;
  3. not only on phones, and not behind ?phone=mock: wide, mock and classic each make them too;
  4. a fetch that fails is swallowed: no page error, and the page still draws;
  5. the block is in the page the server serves, and names cache 'reload'.

Run:  python tests/test_r1605_page_heal.py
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
WANT = ['/app', '/app/v2', '/app?phone=v2']
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:300] if x and not c else ''))
    if not c:
        fails.append(n)


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

# Every fetch the page makes, with its options and whether the load event had fired by then.
SPY = """(() => {
  window.__loaded = false;
  window.addEventListener('load', () => { window.__loaded = true; }, true);
  window.__fetches = [];
  const real = window.fetch.bind(window);
  window.fetch = function (u, o) {
    window.__fetches.push({ u: String(u), cache: o && o.cache, cred: o && o.credentials, loaded: window.__loaded });
    return real(u, o);
  };
})();"""
HEALS = "() => window.__fetches.filter(f => /^\\/app(\\/v2|\\?phone=v2)?$/.test(f.u))"
AWAY_AND_BACK = """() => {
  const set = (h) => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => h });
    document.dispatchEvent(new Event('visibilitychange'));
  };
  set(true); set(false);
}"""


def load(b, *, width=390, query='', fail_heal=False):
    mobile = width <= 768
    ctx = b.new_context(viewport={'width': width, 'height': 844 if mobile else 900},
                        is_mobile=mobile, has_touch=mobile)
    ctx.add_init_script(SPY)
    st = {'navs': [], 'heal_reqs': []}

    def app(r):
        url = r.request.url
        if 'pin-check=' in url:
            return r.fulfill(status=200, content_type='text/html', body=HTML)
        if r.request.is_navigation_request():
            st['navs'].append(url)
            return r.fulfill(status=200, content_type='text/html', body=HTML)
        st['heal_reqs'].append(url)
        if fail_heal:
            return r.abort()
        return r.fulfill(status=200, content_type='text/html', body=HTML, headers={'Cache-Control': 'no-store'})
    ctx.route(re.compile(r'.*/app(/v2)?(\?.*)?$'), app)
    ctx.route('**/api/**', lambda r: r.fulfill(status=404, content_type='application/json', body='{}'))
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + 'v2.html' + query, wait_until='load')
    pg.wait_for_timeout(1200)
    return ctx, pg, st, errs


def heal_ok(h):
    return (sorted(f['u'] for f in h) == sorted(WANT)
            and all(f['cache'] == 'reload' and f['cred'] == 'same-origin' and f['loaded'] for f in h))


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1. Phone width.
    ctx, pg, st, errs = load(b)
    h = pg.evaluate(HEALS)
    check('phone: exactly the three bare addresses, cache reload, same-origin, after load', heal_ok(h), h)
    check('phone: the three reached the server as fetches, not navigations',
          len(st['heal_reqs']) == 3 and len(st['navs']) == 0, st)

    # 2. Once per load.
    pg.evaluate("() => window.dispatchEvent(new Event('load'))")
    pg.evaluate(AWAY_AND_BACK)
    pg.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
    pg.wait_for_timeout(1500)
    h2 = pg.evaluate(HEALS)
    check('once per load: a second load event, coming back and a restored pageshow add none',
          len(h2) == 3 and len(st['heal_reqs']) == 3, [h2, st])
    check('phone: no page errors', not errs, errs)
    ctx.close()

    # 3. Every width, and not behind ?phone=mock.
    for name, kw in (('wide', {'width': 1400}), ('mock', {'query': '?phone=mock'}),
                     ('classic', {'query': '?phone=classic'})):
        ctx, pg, st, errs = load(b, **kw)
        h = pg.evaluate(HEALS)
        check(name + ': the three heal fetches are made', heal_ok(h), h)
        check(name + ': no page errors', not errs, errs)
        ctx.close()

    # 4. A failing fetch is swallowed.
    ctx, pg, st, errs = load(b, fail_heal=True)
    h = pg.evaluate(HEALS)
    check('failing: the three were tried', len(h) == 3 and len(st['heal_reqs']) == 3, [h, st])
    check('failing: no page error and nothing unhandled', not errs, errs)
    check('failing: the phone view still drew', pg.evaluate("() => !!document.getElementById('pv2')"))
    ctx.close()

    b.close()

# 5. The block is in the page as served, and names cache 'reload'.
at = HTML.find('R-IV.1605(d)')
start = HTML.rfind('<script>', 0, at) if at >= 0 else -1
blk = re.match(r"<script>.*?</script>", HTML[start:], re.S) if start >= 0 else None
check('the heal block is in v2.html', blk is not None)
code = re.sub(r'/\*.*?\*/', '', blk.group(0), flags=re.S) if blk else ''
check("the code (comments stripped) names cache 'reload' and all three addresses",
      "cache: 'reload'" in code and all("'%s'" % u in code for u in WANT), code[:300])
check('the code has no mock gate', 'mock' not in code, code[:300])

srv.shutdown()
say(('ALL PASS' if not fails else '%d FAILED: %s' % (len(fails), fails)))
sys.exit(1 if fails else 0)

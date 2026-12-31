"""R-IV.1646(b), R-IV.1647(c) and R-IV.1648(h): the new phone look (?phone=next) in its hard cases, at 360 x 740.

Run:  python tests/test_r1646_phone_next_states.py

Late, closed, missing, warming, failed, the breaker on a half day, long words, a big day, old numbers.
EVERY FIGURE IS MADE UP (the repo is public). The browser clock is SET to 13:00 ET Wed 2026-12-16 and
moved by hand; the page polls Home every 15 seconds and a screen every 60.
"""
import copy
import http.server
import json
import os
import socketserver
import sys
import threading
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'frontend')
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc)
AT, OLD = '2026-12-16T17:58:00+00:00', '2026-12-16T15:12:00+00:00'
LIME, RED, TEAL, GREY, WHITE = (124, 255, 107), (255, 92, 51), (20, 184, 166), (139, 152, 173), (226, 232, 240)
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:400] if x and not c else ''))
    if not c:
        fails.append(n)


# ── made-up answers, in the shape of the phone's contract ────────────────────────────────────
def tile(key, name, symbol, last, pct, ud, **kw):
    return dict({'key': key, 'name': name, 'symbol': symbol, 'state': 'ok', 'last': last, 'pct': pct, 'ud': ud, 'as_of': AT}, **kw)


def answers():
    calls = {'market_mix': {'state': 'ok', 'word': 'TORO MINOR', 'lean': 'bull', 'position': 63, 'as_of': AT},
             'regime': {'state': 'ok', 'word': 'UPTREND', 'lean': 'bull', 'number': 4, 'ribbon': ['uptrend'] * 40, 'settled': '2026-12-15', 'as_of': AT},
             'crowd': {'state': 'ok', 'word': 'BULLS CROWDED', 'lean': 'notable', 'positions': {'PUT/CALL': 93, 'FUTURES': 61}, 'fact': {'extreme': 1, 'of': 2}, 'as_of': AT},
             'premium': {'state': 'ok', 'word': 'PREMIUM RICH', 'lean': 'notable', 'position': 71, 'fact': {'implied': 17.7, 'realized': 12.9}, 'as_of': AT}}
    sq = {'20': {'above': True}, '50': {'above': True}, '200': {'above': False}}
    home = {'state': 'ok', 'version': 1, 'built_at': '2026-12-16T17:59:55+00:00', 'session': 'regular', 'half_day': False,
            'last_session': '2026-12-15', 'header': {'index_as_of': AT}, 'calls': calls,
            'kill_switch': {'state': 'ok', 'active': False, 'display_state': 'CLEAR'}, 'alarm': {'on': False},
            'trend': {'rows': {'SPY': sq, 'QQQ': sq, 'IWM': sq}},
            'tiles': [tile('spx', 'S&P', 'SPY', 612.4, 2.31, 2.4), tile('ndx', 'Nasdaq', 'QQQ', 531.8, -1.12, -0.9),
                      tile('rut', 'Russell', 'IWM', 233.1, 0.44, 0.4), tile('vix', 'VIX', '^VIX', 17.6, None, 0.5, change_pts=0.8, curve_ratio=0.9),
                      tile('tnx', '10-year yield', '^TNX', 4.44, None, -2.3, change_bp=-9.1), tile('credit', 'Credit', 'HYG', None, 0.14, 0.6, spread_bp=301),
                      tile('oil', 'Crude', 'USO', 78.12, 1.6, 0.8), tile('dxy', 'Dollar index', 'DXY', 101.2, -0.31, -0.7),
                      tile('gold', 'Gold', 'GLD', 401.7, 0.52, 0.5)],
            'tape': {'tide': {'state': 'ok', 'word': 'BULL FLOW', 'net': 143e6, 'as_of': AT},
                     'breadth': {'state': 'ok', 'd20': 74, 'd50': 58, 'd200': 33, 'date': '2026-12-15'},
                     'sectors': {'state': 'ok', 'spy': 0.6, 'beating': 5, 'of': 11, 'as_of': AT,
                                 'rows': [{'symbol': s, 'pct': round(1.7 - 0.31 * i, 2)} for i, s in enumerate(
                                     ('XLK', 'XLY', 'XLC', 'XLI', 'XLF', 'XLB', 'XLV', 'XLE', 'XLP', 'XLRE', 'XLU'))]}},
            'open_map': {'state': 'ok', 'word': 'IN VALUE', 'y_low': 600.0, 'y_high': 615.0, 'val': 604.0, 'vah': 611.0, 'poc': 607.0, 'close': 608.0, 'now': 609.0, 'as_of': AT},
            'world': {'state': 'ok', 'rows': [{'name': 'NIKKEI', 'city': 'Tokyo', 'pct': 0.8, 'open': False, 'state': 'ok'}]},
            'next': {'dates': [{'date': '2026-12-17', 'kind': 'report', 'label': 'Jobless claims'}, {'date': '2026-12-24', 'kind': 'half_day', 'close_at': '2026-12-24T18:00:00+00:00'}]}}
    env = {'state': 'ok', 'version': 1, 'built_at': '2026-12-16T17:59:55+00:00', 'session': 'regular'}

    def fut(s, p, **kw):
        return dict({'symbol': s, 'state': 'ok', 'last': 100.0 + p, 'pct': p, 'night_low': 99.2, 'night_high': 101.4, 'y_low': 98.8, 'y_high': 101.9,
                     'close': 100.0, 'spark': [0, 0.2, 0.1, p], 'as_of': AT}, **kw)
    scr = {
        'futures': dict(env, indexes={'state': 'ok', 'rows': [fut(s, p) for s, p in (('SPY', 0.6), ('QQQ', -0.7), ('IWM', 0.4), ('DIA', 0.5))]},
                        others={'state': 'ok', 'rows': [fut(s, p) for s, p in (('USO', 1.6), ('GLD', 0.5), ('SLV', -0.8), ('UNG', 2.2), ('IEF', 0.1), ('BTC', -1.9))]}),
        'flow': dict(env, tide={'state': 'ok', 'word': 'BULL FLOW', 'net': 143e6, 'calls': [0, 4e7, 9e7], 'puts': [0, -2e7, -5e7], 'as_of': AT}),
        'sectors': dict(env, today={'state': 'ok', 'spy': {'pct': 0.6}, 'as_of': AT, 'rows': [
            {'symbol': s, 'pct': round(1.7 - 0.31 * i, 2), 'vs_spy_20d': 'ahead' if i < 5 else 'behind'} for i, s in enumerate(
                ('XLK', 'XLY', 'XLC', 'XLI', 'XLF', 'XLB', 'XLV', 'XLE', 'XLP', 'XLRE', 'XLU'))]},
            above={'state': 'ok', 'd20': 74, 'd50': 58, 'd200': 33, 'date': '2026-12-15'}),
        'rates': dict(env, ten={'state': 'ok', 'pct': 4.44, 'change_bp': -9.1, 'ud': -2.3, 'as_of': AT},
                      two={'state': 'ok', 'pct': 4.21, 'change_bp': -5.2, 'ud': -1.1, 'as_of': '2026-12-15'},
                      s2s10={'state': 'ok', 'bp': 23, 'word': 'flat', 'as_of': '2026-12-14'},
                      credit={'state': 'ok', 'bp': 301, 'change_20d_bp': 7, 'ud': 2.6, 'as_of': '2026-12-14'},
                      breakeven={'state': 'ok', 'pct': 2.33, 'change_20d_bp': 4, 'as_of': '2026-12-15'},
                      dollar={'state': 'ok', 'last': 101.2, 'pct': -0.31, 'ud': -0.7, 'as_of': AT},
                      curve={'state': 'ok', 'tenors': [{'tenor': t, 'today': v, 'month_ago': v + 0.1} for t, v in (('2Y', 4.21), ('10Y', 4.44), ('30Y', 4.8))]}),
        'vol': dict(env, premium={'state': 'ok', 'word': 'PREMIUM RICH', 'as_of': AT, 'rows': [{'symbol': 'SPY', 'state': 'ok', 'implied': 17.7, 'realized': 12.9}]},
                    curve={'state': 'ok', 'as_of': AT, 'points': [{'tenor': t, 'value': v} for t, v in (('9D', 15.2), ('1M', 17.6), ('3M', 19.4), ('6M', 20.3))]},
                    exit_cost={'state': 'ok', 'value': 1.7, 'notable': True, 'as_of': AT}, put_markup={'state': 'ok', 'value': 5.4, 'usual': 4.4, 'as_of': AT},
                    cheap_dear={'state': 'ok', 'universe': 150, 'as_of': AT, 'cheap': [{'symbol': 'AAA', 'pct': 61}], 'dear': [{'symbol': 'ZZZ', 'pct': 190, 'earnings': '2026-12-22'}]}),
        'levels': dict(env, rows=[{'symbol': 'SPY', 'state': 'ok', 'word': 'ABOVE VALUE', 'now': 612.4, 'y_low': 600.0, 'y_high': 615.0, 'val': 604.0, 'vah': 611.0, 'poc': 607.0,
                                   'close': 608.0, 'on_low': 606.0, 'on_high': 610.0, 'range_used_pct': 86, 'first_hour': 'BROKE UP', 'as_of': AT}]),
        'next': dict(env, days=[{'date': '2026-12-%d' % d, 'size_pct': 0.6, 'kind': 'normal'} for d in (17, 18, 21, 22, 23)],
                     dates=[{'date': '2026-12-24', 'kind': 'half_day', 'close_at': '2026-12-24T18:00:00+00:00', 'size_pct': 0.5}]),
    }
    return {'home': home, 'screens': scr}


def set_state(x, state):
    """Every object that has a state, below the envelopes."""
    if isinstance(x, dict):
        if 'state' in x:
            x.update(state=state, as_of=OLD)
        for v in x.values():
            set_state(v, state)
    elif isinstance(x, list):
        for v in x:
            set_state(v, state)


def all_in(state):
    a = answers()
    for k in ('calls', 'tiles', 'tape', 'open_map', 'world'):
        set_state(a['home'][k], state)
    for s in a['screens'].values():
        for k, v in s.items():
            set_state(v, state)
    return a


# ── the server, the page ─────────────────────────────────────────────────────────────────────
class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        return os.path.join(ROOT, p.split('?')[0].lstrip('/') or 'v2.html')


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/v2.html?phone=next' % srv.server_address[1]
SERVED = {'a': None, 'mode': 'good'}


def route(r):
    u = r.request.url
    if '/api/phone/' not in u:
        if SERVED.get('hold') is not None:
            return SERVED['hold'].append(r)
        return r.fulfill(status=401 if SERVED.get('signed_out') else 404, content_type='application/json', body='{}')
    if SERVED['mode'] == 'fail':
        return r.fulfill(status=502, content_type='application/json', body='{}')
    if SERVED['mode'] == 'warming':
        return r.fulfill(status=200, content_type='application/json', body='{"state": "warming", "version": 1}')
    a = SERVED['a']
    r.fulfill(status=200, content_type='application/json', body=json.dumps(a['home'] if u.split('?')[0].endswith('/home') else a['screens'][u.split('?')[0].rsplit('/', 1)[1]]))


# Android's monospace is 0.6 em a letter and this PC's Consolas 0.55, so a line can fit here and run past
# its card on the phone. Courier New is 0.6. Every monospace stack in the look names one of these two.
WIDE = """document.addEventListener('DOMContentLoaded', () => { const s = document.createElement('style');
  s.textContent = "@font-face{font-family:'SFMono-Regular';src:local('Courier New')}@font-face{font-family:'Menlo';src:local('Courier New')}";
  document.head.appendChild(s); });"""
SCREENS = ('home', 'futures', 'flow', 'sectors', 'rates', 'vol', 'levels', 'next')
# Every painted colour under `sel`, squares aside: they are the last closes' trend, not this price.
PAINT = """(sel) => { const out = []; document.querySelectorAll(sel).forEach(root => [root, ...root.querySelectorAll('*')].forEach(n => {
  if (n.closest('.r2-sq')) return; const c = getComputedStyle(n);
  const txt = [...n.childNodes].some(k => k.nodeType === 3 && k.textContent.trim());
  if (txt) out.push(['text', c.color, n.textContent.trim().slice(0, 18)]);
  if (c.backgroundColor !== 'rgba(0, 0, 0, 0)') out.push(['fill', c.backgroundColor, n.className]);
  if (parseFloat(c.borderTopWidth) > 0) out.push(['border', c.borderTopColor, n.className]);
  if (n.getAttribute && n.getAttribute('stroke')) out.push(['stroke', c.stroke, n.tagName]); })); return out; }"""
PAST = """(sel) => { const out = []; document.querySelectorAll(sel + ' .r2-card,' + sel + ' .r2-mini,' + sel + ' .r2-tile,' + sel + ' .r2-call,' + sel + ' .r2-strip,' + sel + ' .r2-drow').forEach(b => {
  const c = getComputedStyle(b), right = b.getBoundingClientRect().right - parseFloat(c.paddingRight) - parseFloat(c.borderRightWidth);
  b.querySelectorAll('span,b').forEach(n => { if (![...n.childNodes].some(k => k.nodeType === 3 && k.textContent.trim())) return;
    const q = document.createRange(); q.selectNodeContents(n); const w = q.getBoundingClientRect(); if (w.width && w.right > right + 0.6) out.push(n.textContent.trim().slice(0, 24) + ' +' + (w.right - right).toFixed(1)); }); }); return out; }"""


def rgb(s):
    return tuple(int(float(x)) for x in s[s.index('(') + 1:s.index(')')].split(',')[:3])


def loud(rows):
    return [r for r in rows if rgb(r[1]) in (LIME, RED, TEAL)]


def el(n):
    return '#r2 [data-r2-n="%d"]' % SCREENS.index(n)


def open_page(b, a, mode='good', word=''):
    SERVED.update(a=a, mode=mode)
    ctx = b.new_context(viewport={'width': 360, 'height': 740}, is_mobile=True, has_touch=True)
    ctx.clock.install(time=NOW)
    pg = ctx.new_page()
    pg.add_init_script(WIDE)
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)) if '127.0.0.1' in (getattr(e, 'stack', '') or '') else None)
    pg.route('**/api/**', route)
    pg.goto(BASE + word, wait_until='domcontentloaded')
    pg.wait_for_selector('#r2 .r2-screen')
    pg.clock.run_for(400)
    pg.wait_for_timeout(500)
    return pg, ctx, errs


def swipe(pg, n):
    pg.evaluate("(n) => { const t = document.querySelector('#r2 .r2-track'); t.scrollTo({left: n * t.clientWidth, behavior: 'instant'}); }", SCREENS.index(n))
    for _ in range(4):
        pg.wait_for_timeout(120)
        pg.clock.run_for(100)
    pg.wait_for_timeout(200)


def text(pg, sel):
    return pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => n.innerText.replace(/\\s+/g, ' ').trim())", sel)


with sync_playwright() as p:
    b = p.chromium.launch()

    # an ordinary day: everything inside its card, and the words the ruling set
    pg, ctx, errs = open_page(b, answers())
    wide = pg.evaluate("() => { const s = document.createElement('span'); s.className = 'm'; s.style.cssText = 'font-size:100px;position:absolute'; s.textContent = 'M'; document.querySelector('#r2').appendChild(s); const w = s.getBoundingClientRect().width; s.remove(); return w; }")
    check('the measuring font is as wide as the phone\'s (0.6 em)', 59 < wide < 61.5, wide)
    check('home: nothing runs past its card', not pg.evaluate(PAST, el('home')), pg.evaluate(PAST, el('home')))
    check('(b)1 a half day reads "Half day, 11 AM MT"', any('Half day, 11 AM MT' in t for t in text(pg, el('home') + ' .r2-strip')))
    for n in SCREENS[1:]:
        swipe(pg, n)
        check(n + ': nothing runs past its card', not pg.evaluate(PAST, el(n)), pg.evaluate(PAST, el(n)))
    check('(b)1 the same words on NEXT', text(pg, el('next') + ' .r2-dt') == ['Half day, 11 AM MT'], text(pg, el('next') + ' .r2-dt'))
    rates = ' | '.join(text(pg, el('rates') + ' .r2-tile'))
    check('(b)11 a number older than the last session carries its weekday',
          'MON +7 in 20d' in rates and 'MON flat' in rates and 'TUE' not in rates, rates)
    check('(b)10 the 20-day legend shows with dots', '20 days vs SPY' in ' '.join(text(pg, el('sectors') + ' .r2-hr')))
    check('no page error on an ordinary day', not errs, errs)
    ctx.close()

    # (b)4 late: grey all through
    pg, ctx, errs = open_page(b, all_in('stale'))
    for n in SCREENS[:7]:
        if n != 'home':
            swipe(pg, n)
        sel = {'home': '#r2 .r2-call,#r2 .r2-tile,#r2 .r2-pair .r2-mini,#r2 .r2-cells'}.get(n, el(n) + ' .r2-card,' + el(n) + ' .r2-tile,' + el(n) + ' .r2-mini')
        got = loud(pg.evaluate(PAINT, sel))
        check('(b)4 %s, late: no lime, vermilion or teal left' % n, not got, got[:6])
        check('(b)4 %s, late: nothing runs past its card' % n, not pg.evaluate(PAST, el(n)), pg.evaluate(PAST, el(n)))
    check('(b)4 a late tile shows its own time in Mountain', any('8:12 AM MT' in t for t in text(pg, '#r2 .r2-tile')))
    check('no page error when everything is late', not errs, errs)
    ctx.close()

    # R-IV.1647(c)14: late since another day says the day; (c)15 the night's estimate says so; (c)16 closed on RATES
    a = answers()
    a['home']['tiles'][0].update(state='stale', as_of='2026-12-15T21:00:00+00:00')
    a['home']['tiles'][1].update(state='stale', as_of='2026-12-16T15:12:00+00:00')
    a['home']['tiles'][6].update(state='stale', as_of='2026-12-15')
    a['screens']['rates']['ten']['approx'] = True
    a['screens']['rates']['thirty'] = {'state': 'closed', 'pct': 4.8, 'change_bp': -3.3, 'ud': -0.6, 'as_of': AT}
    a['screens']['rates']['dollar']['state'] = 'closed'
    a['screens']['rates']['yen'] = {'state': 'closed', 'last': 151.2, 'pct': 0.4, 'ud': 0.6, 'as_of': AT}
    pg, ctx, errs = open_page(b, a)
    small = text(pg, el('home') + ' .r2-ts')
    check('(c)14 late since another day says the day, and the same day says the hour', (small[0], small[1], small[6]) == ('TUE', '8:12 AM MT', 'TUE'), small)
    swipe(pg, 'rates')
    check('(c)15 the big 10-year carries the estimate mark', text(pg, el('rates') + ' .r2-huge') == ['\u22484.44%'], text(pg, el('rates') + ' .r2-huge'))
    shut = [t for t in pg.evaluate("(s) => [...document.querySelectorAll(s)].map(t => [t.innerText.replace(/\\s+/g, ' '), getComputedStyle(t).opacity])", el('rates') + ' .r2-tile') if 'CLOSE' in t[0] and float(t[1]) < 0.8]
    check('(c)16 30-YEAR, DOLLAR and YEN are asleep when closed', [t[0].split(' ')[0] for t in shut] == ['30-YEAR', 'DOLLAR', 'YEN'], shut)
    ctx.close()

    # (b)5 closed: asleep, with CLOSE
    a = all_in('closed')
    a['home'].update(session='closed')
    a['home']['tiles'][5] = tile('btc', 'Bitcoin', 'BTC-USD', 90210.0, -1.9, -0.8, state='closed')      # its place outside the session
    for t, s in zip(a['home']['tiles'], ('ES=F', 'NQ=F', 'RTY=F')):
        t['symbol'] = s
    pg, ctx, errs = open_page(b, a)
    tiles = pg.evaluate("() => [...document.querySelectorAll('#r2 [data-r2-n=\"0\"] .r2-tile')].map(t => [t.innerText.replace(/\\s+/g, ' '), getComputedStyle(t).opacity])")
    bad = [t for t in tiles if 'CLOSE' not in t[0] or float(t[1]) > 0.8]
    check('(b)5 every closed tile on Home is dimmed and says CLOSE', len(tiles) == 9 and not bad, bad)
    check('(b)5 an index tile keeps its squares, and CLOSE takes the small line',
          pg.evaluate("() => { const t = document.querySelector('#r2 .r2-tile'); return !!t.querySelector('.r2-sq') && t.querySelector('.r2-ts').textContent; }") == 'CLOSE')
    for n, sel in (('futures', '.r2-frow'), ('rates', '.r2-tile'), ('levels', '.r2-lv')):
        swipe(pg, n)
        rows = pg.evaluate("(s) => [...document.querySelectorAll(s)].map(t => [t.innerText.replace(/\\s+/g, ' '), getComputedStyle(t).opacity])", el(n) + ' ' + sel)
        bad = [t for t in rows if 'CLOSE' not in t[0] or float(t[1]) > 0.8]
        check('(b)5 every closed row on %s is dimmed and says CLOSE' % n, rows and not bad, bad)
        check('(b)5 %s, closed: nothing runs past its card' % n, not pg.evaluate(PAST, el(n)), pg.evaluate(PAST, el(n)))
    ctx.close()

    # R-IV.1678: the VIX has its own bars from 3:15 ET; with none it is a close, and says so
    vix = "() => { const t = [...document.querySelectorAll('#r2 [data-r2-n=\"0\"] .r2-tile')].find(x => x.innerText.startsWith('VIX')); return [t.innerText.replace(/\\s+/g, ' ').trim(), getComputedStyle(t.querySelector('.r2-tn')).color, Number(getComputedStyle(t).opacity)]; }"
    for name, kw, want, colour, awake in (
            ('before the open, from its own bars', dict(last=17.27, pct=16.5, ud=2.5, change_pts=2.45, live=True), 'VIX 17.3 +2.5', TEAL, True),
            ('before the open, a close', dict(last=14.82, pct=None, ud=None, live=False, state='closed', as_of='2026-12-15', curve_ratio=0.79), 'VIX CLOSE 14.8 calm', WHITE, False)):
        a = answers()
        a['home'].update(session='pre_market')
        a['home']['tiles'][3] = tile('vix', 'VIX', '^VIX', **kw)
        pg, ctx, errs = open_page(b, a)
        got = pg.evaluate(vix)
        check('R-IV.1678 the VIX %s' % name, got[0] == want and rgb(got[1]) == colour and (got[2] == 1) == awake and not errs, (got, errs))
        ctx.close()

    # (b)2 the breaker on a half day; (b)6 breadth with its day; (b)9 a two-line word
    a = answers()
    a['home'].update(half_day=True, kill_switch={'state': 'ok', 'active': True, 'display_state': 'TRIPPED'})
    a['home']['calls']['regime'].update(word='CRASH LIQUIDATION', lean='bear')
    a['home']['tape']['breadth'].update(d20=71, d50=46, d200=31, date='2026-12-14')
    pg, ctx, errs = open_page(b, a)
    head = pg.evaluate("""() => { const t = document.querySelector('#r2 .r2-top'), n = t.querySelector('.r2-brand'), r = n.getBoundingClientRect();
      const k = [...t.children].filter(x => x.offsetParent && x.textContent.trim()).map(x => x.getBoundingClientRect());
      return {name: n.textContent, w: r.width, h: r.height, says: n.getAttribute('aria-label'), clash: k.some((x, i) => i && x.left < k[i - 1].right - 0.5), text: t.innerText.replace(/\\s+/g, ' ')}; }""")
    check('(b)2 beside BREAKER the name is its first letter, 44 px, and nothing overlaps',
          head['name'] == 'P' and head['w'] >= 44 and head['h'] >= 44 and not head['clash'] and 'HALF DAY' in head['text'] and 'BREAKER' in head['text'], head)
    check('(b)6 breadth with its day fits its card', not pg.evaluate(PAST, el('home')), pg.evaluate(PAST, el('home')))
    check('(b)6 and says the day', any('MON' in t and '71 46 31' in t for t in text(pg, el('home') + ' .r2-mini')), text(pg, el('home') + ' .r2-mini'))
    tall = pg.evaluate("(s) => { const e = document.querySelector(s); return e.scrollHeight - e.clientHeight; }", el('home'))
    check('(b)9 a two-line regime word leaves Home no taller than its screen', tall == 0, tall)
    ctx.close()

    # (b)7 FAIR is white; (b)8 a big day still has shades; (b)10 no dots, no legend; (b)12 the tile's name; (b)13 the key
    a = answers()
    a['screens']['vol']['premium']['word'] = 'PREMIUM FAIR'
    for i, r in enumerate(a['screens']['sectors']['today']['rows']):
        r.update(pct=round(-6.6 + 0.52 * i, 2), vs_spy_20d=None)
    a['home'].update(session='overnight')
    pg, ctx, errs = open_page(b, a)
    labels = [t.split(' ')[0] for t in text(pg, el('home') + ' .r2-tl')[:3]]
    check('(b)12 an index tile has its fund\'s name at every hour (R-IV.1690)', labels == ['SPY', 'QQQ', 'IWM'], labels)
    swipe(pg, 'vol')
    word = pg.evaluate("(s) => { const n = document.querySelector(s); return [n.textContent, getComputedStyle(n).color]; }", el('vol') + ' .r2-big')
    check('(b)7 FAIR is white', word[0] == 'FAIR' and rgb(word[1]) == WHITE, word)
    pg.click('#r2 .r2-q')
    pg.wait_for_timeout(200)
    check('(b)13 the key explains E', 'E: reports earnings within two weeks.' in ' '.join(text(pg, '#r2 .r2-keybox')))
    pg.click('#r2 [data-r2-close]')
    swipe(pg, 'sectors')
    shades = pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => getComputedStyle(n).backgroundColor)", el('sectors') + ' .r2-stile')
    check('(b)8 on a day of -1% to -7% no two sectors share a shade', len(set(shades)) == len(shades) == 12, shades)
    check('(b)10 without dots there is no legend for them', '20 days vs SPY' not in ' '.join(text(pg, el('sectors') + ' .r2-hr')))
    ctx.close()

    # R-IV.1650(d) an index row with neither range draws no bar; one range is enough for it
    a = answers()
    rows = a['screens']['futures']['indexes']['rows']
    rows[1].update(night_low=None, night_high=None, y_low=None, y_high=None)
    rows[2].update(night_low=None, night_high=None)
    pg, ctx, errs = open_page(b, a)
    swipe(pg, 'futures')
    got = pg.evaluate("(s) => [...document.querySelectorAll(s)].slice(0, 4).map(n => [n.querySelectorAll('.r2-nbar').length, n.innerText.replace(/\\s+/g, ' ')])", el('futures') + ' .r2-frow')
    check('R-IV.1650(d) with neither range an index row has no bar and keeps its name, change and price',
          len(got) == 4 and got[1][0] == 0 and 'QQQ' in got[1][1] and '0.70%' in got[1][1] and '99.30' in got[1][1], got)
    check('R-IV.1650(d) one range is enough for the bar', [x[0] for x in got] == [1, 0, 1, 1], got)
    check('R-IV.1650(d) no page error', not errs, errs)
    ctx.close()

    # two reports on one day are one label; two dates that do not both fit are one, never cut
    a = answers()
    a['home']['next']['dates'] = [{'date': '2027-01-28', 'kind': 'report', 'label': 'GDP, PCE'}, {'date': '2026-12-24', 'kind': 'half_day', 'close_at': '2026-12-24T18:00:00+00:00'}]
    pg, ctx, errs = open_page(b, a)
    check('a two-report day and a half day fit side by side', len(text(pg, el('home') + ' .r2-strip > span')) == 2, text(pg, el('home') + ' .r2-strip > span'))
    ctx.close()
    a['home']['next']['dates'] = [{'date': '2027-01-14', 'kind': 'report', 'label': 'CPI, Retail sales'}, {'date': '2027-01-27', 'kind': 'report', 'label': 'Jobs report, FOMC 2pm'}]
    pg, ctx, errs = open_page(b, a)
    got = pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => [n.innerText.replace(/\\s+/g, ' '), n.scrollWidth > n.clientWidth + 1])", el('home') + ' .r2-strip > span')
    check('two dates too long for the strip are the nearer one, uncut', got == [['THU 14 CPI, Retail sales', False]], got)
    ctx.close()

    # R-IV.1648(h)18 bonds beside a big move; (h)19 the strongest shades
    for word, colour in (('CUSHION', LIME), ('FALLING TOO', RED), ('RISING TOO', LIME), ('FALLING', WHITE), ('FLAT', WHITE)):
        a = answers()
        a['home']['alarm'] = {'on': True, 'side': 'up', 'what': 'S&P', 'pct': 3.4, 'usual_x': 3.6, 'curve': {'ratio': 0.9, 'word': 'CALM'},
                              'sectors': {'word': 'ONE TRADE', 'same_way': 11, 'of': 11}, 'bonds': {'word': word, 'yield_30y_change_bp': -4.0}}
        for i, r in enumerate(a['screens']['sectors']['today']['rows']):
            r.update(pct=4.0 if i < 6 else -4.0)
        pg, ctx, errs = open_page(b, a)
        got = pg.evaluate("() => { const n = [...document.querySelectorAll('#r2 .r2-tri')].pop().querySelector('.r2-tw'); return [n.textContent, getComputedStyle(n).color]; }")
        check('(h)18 BONDS says %s in its colour' % word, got[0] == word and rgb(got[1]) == colour, got)
        check('(h)18 with %s nothing runs past its card' % word, not pg.evaluate(PAST, el('home')), pg.evaluate(PAST, el('home')))
        if word == 'FLAT':
            swipe(pg, 'sectors')
            top = set(pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => getComputedStyle(n).backgroundColor)", el('sectors') + ' .r2-stile'))
            check('(h)19 the strongest lime is 0.50 and the strongest vermilion 0.70', {'rgba(124, 255, 107, 0.5)', 'rgba(255, 92, 51, 0.7)'} <= top, top)
        ctx.close()

    # (h)17 the older panel (?book=old, or BOOK's files not to be had) opens at the top, without the desktop's
    # header, and closes back to the new look. The new BOOK has its own script, test_r1662_phone_book.py.
    pg, ctx, errs = open_page(b, answers(), word='&book=old')
    pg.click('#r2 [data-r2-book]')
    for _ in range(12):
        pg.clock.run_for(300)
        pg.wait_for_timeout(150)
        if pg.evaluate("() => document.documentElement.classList.contains('pp-open')"):
            break
    pg.clock.run_for(800)
    pg.wait_for_timeout(500)
    book = pg.evaluate("() => { const p = document.querySelector('.pp-panel.open'), t = document.querySelector('.v2-topbar'); return {open: !!p, top: p && Math.round(p.getBoundingClientRect().top), header: t ? getComputedStyle(t).display : null, look: getComputedStyle(document.querySelector('#r2')).display}; }")
    check('(h)17 BOOK opens at the top of the screen, with no desktop header', book == {'open': True, 'top': 0, 'header': 'none', 'look': 'none'}, book)
    if book['open']:
        pg.click('.pp-panel .pp-x')
        pg.clock.run_for(1000)
        pg.wait_for_timeout(400)
    back = pg.evaluate("() => [document.documentElement.classList.contains('pp-open'), getComputedStyle(document.querySelector('#r2')).display, document.querySelectorAll('#r2 [data-r2-n=\"0\"] .r2-tn').length]")
    check('(h)17 and closes back to the new look', back == [False, 'flex', 9], back)
    ctx.close()

    # ── R-IV.1661: five faults SPINE saw on the first live evening (Thu 12-24, after the half day) ──
    # the tide's longest word and a long number stay on one line, inside the card
    a = answers()
    a['screens']['flow']['tide'].update(state='closed', word='PREMIUM SELLING', net=-482.3e6)
    pg, ctx, errs = open_page(b, a)
    swipe(pg, 'flow')
    box = pg.evaluate("""(s) => { const c = document.querySelector(s + ' .r2-card'), w = c.querySelector('.r2-big').getBoundingClientRect(),
      n = c.querySelector('.r2-bn').getBoundingClientRect(), k = c.getBoundingClientRect();
      return {lines: Math.round(n.height), apart: n.left - w.right, inside: k.right - n.right}; }""", el('flow'))
    check('R-IV.1661 PREMIUM SELLING and its number: one line, apart, inside the card', box['lines'] < 34 and box['apart'] >= 4 and box['inside'] >= 8, box)
    ctx.close()

    # R-IV.1690: a fund stands in for oil and gold: its percent is the reading, its price is said to be its own
    pg, ctx, errs = open_page(b, answers())
    tiles = [' '.join(x.split()) for x in text(pg, '#r2 .r2-tile')]
    oil, gold = [next((x for x in tiles if x.startswith(n)), '') for n in ('OIL', 'GOLD')]
    check('R-IV.1690 oil and gold show the percent, and the price under the fund\'s name',
          oil == 'OIL +1.60% USO 78.12' and gold == 'GOLD +0.52% GLD 401.70', (oil, gold))
    swipe(pg, 'futures')
    names = [' '.join(x.split())[:14] for x in text(pg, el('futures') + ' .r2-fname')]
    check('R-IV.1690 the screen is MARKETS and names each market beside its fund',
          names[:2] == ['S&P SPY', 'Nasdaq QQQ'] and 'Oil USO' in names and '10-yr note IEF' in names and 'Bitcoin BTC' in names, names)
    check('R-IV.1690 no page error', not errs, errs)
    ctx.close()

    # a small line needs eight points; two points all draw the same rise
    a = answers()
    rows = a['screens']['futures']['others']['rows']
    rows[0]['spark'], rows[1]['spark'] = [0, 0.4], [0, .1, .2, .1, .3, .2, .4, .5]
    pg, ctx, errs = open_page(b, a)
    swipe(pg, 'futures')
    drawn = pg.evaluate("(s) => [...document.querySelectorAll(s + ' .r2-card:last-of-type .r2-frow')].slice(0, 2).map(r => !!r.querySelector('svg'))", el('futures'))
    check('R-IV.1661 two points draw no line, eight do', drawn == [False, True], drawn)
    legend = text(pg, el('futures') + ' .r2-card .r2-hd')
    check('R-IV.1661 the navy bar is the last session, not yesterday', 'last session' in legend[0] and 'yesterday' not in ' '.join(legend), legend)
    swipe(pg, 'levels')
    check('R-IV.1661 and on LEVELS too', 'last session' in ' '.join(text(pg, el('levels') + ' .r2-legend')), text(pg, el('levels') + ' .r2-legend'))
    ctx.close()

    # the header's dot: a closed market is not late, a quiet hub is
    DOT = "() => [getComputedStyle(document.querySelector('#r2 .r2-dot')).backgroundColor, document.querySelector('#r2 .r2-agew').textContent]"
    for name, session, tiles, index_as_of, built_at, want, age in (
            ('open, prices two minutes old', 'regular', 'ok', AT, '2026-12-16T17:59:55+00:00', LIME, None),
            ('open, prices hours old', 'regular', 'ok', OLD, '2026-12-16T17:59:55+00:00', (245, 165, 36), None),
            ('closed for a holiday', 'closed', 'closed', '2026-12-14T18:09:00+00:00', '2026-12-16T17:59:30+00:00', GREY, 's'),
            ('after a half day, nothing trades', 'after_hours', 'closed', OLD, '2026-12-16T17:59:30+00:00', GREY, 's'),
            ('closed, and the hub has gone quiet', 'closed', 'closed', OLD, OLD, (245, 165, 36), None),
            ('overnight, the funds trading but late', 'overnight', 'ok', OLD, '2026-12-16T17:59:55+00:00', (245, 165, 36), None)):
        a = answers()
        a['home'].update(session=session, built_at=built_at)
        a['home']['header']['index_as_of'] = index_as_of
        for t in a['home']['tiles'][:3]:
            t.update(state=tiles, as_of=index_as_of)
        pg, ctx, errs = open_page(b, a)
        colour, words = pg.evaluate(DOT)
        check('R-IV.1661 the dot, %s' % name, rgb(colour) == want and (age is None or words.endswith(age)), (colour, words))
        ctx.close()

    # signed out, BOOK asks for the password; leaving BOOK takes the box away (it used to stay until a reload)
    LOOK = "() => [!!document.querySelector('#v2-login'), getComputedStyle(document.querySelector('#r2')).display, location.hash]"

    def settle(pg):
        for _ in range(6):
            pg.clock.run_for(300)
            pg.wait_for_timeout(120)

    pg, ctx, errs = open_page(b, answers(), word='&book=old')
    SERVED['signed_out'] = True
    pg.click('#r2 [data-r2-book]')
    settle(pg)
    check('R-IV.1661 signed out, BOOK shows the sign-in box', pg.evaluate(LOOK) == [True, 'none', '#positions'], pg.evaluate(LOOK))
    size = pg.evaluate("() => { const r = document.querySelector('[data-login-back]').getBoundingClientRect(); return [r.width, r.height]; }")
    check('R-IV.1661 with a Back button a thumb can hit', min(size) >= 44, size)
    pg.go_back()
    settle(pg)
    check("R-IV.1661 the phone's back takes the box away", pg.evaluate(LOOK) == [False, 'flex', ''], pg.evaluate(LOOK))
    pg.click('#r2 [data-r2-book]')
    settle(pg)
    check('R-IV.1661 and BOOK can be asked for again', pg.evaluate(LOOK) == [True, 'none', '#positions'], pg.evaluate(LOOK))
    pg.click('[data-login-back]')
    settle(pg)
    check('R-IV.1661 its own Back button does the same', pg.evaluate(LOOK) == [False, 'flex', ''], pg.evaluate(LOOK))
    SERVED['hold'] = []
    pg.click('#r2 [data-r2-book]')
    settle(pg)
    pg.go_back()
    settle(pg)
    late, SERVED['hold'] = SERVED['hold'], None
    for r in late:
        r.fulfill(status=401, content_type='application/json', body='{}')
    settle(pg)
    check('R-IV.1661 a refusal that comes after BOOK was left draws no box', late and pg.evaluate(LOOK) == [False, 'flex', ''], (len(late), pg.evaluate(LOOK)))
    errs = [e for e in errs if 'GridStack' not in e]      # the desktop's grid library, when its host cannot be reached
    check('no page error through the sign-in box', not errs, errs)
    SERVED['signed_out'] = False
    ctx.close()

    # NEXT: a session's bar goes at its close, and not before
    for name, session, built_at, first in (
            ('before the open', 'pre_market', '2026-12-17T13:00:00+00:00', '17'),
            ('in the session', 'regular', '2026-12-17T18:00:00+00:00', '17'),
            ('after the close', 'after_hours', '2026-12-17T21:30:00+00:00', '18'),
            ('at one minute to four', 'regular', '2026-12-17T20:59:00+00:00', '17'),
            ('just after a half day', 'after_hours', '2026-12-17T18:05:00+00:00', '18'),
            ('overnight before midnight', 'overnight', '2026-12-18T02:00:00+00:00', '18'),
            ('at half past midnight in New York', 'overnight', '2026-12-18T05:30:00+00:00', '18'),
            ('overnight after midnight', 'overnight', '2026-12-18T07:00:00+00:00', '18'),
            ('on the Sunday', 'closed', '2026-12-20T18:00:00+00:00', '21')):
        a = answers()
        a['screens']['next'].update(session=session, built_at=built_at)
        pg, ctx, errs = open_page(b, a)
        swipe(pg, 'next')
        got = pg.evaluate("(s) => { const d = [...document.querySelectorAll(s + ' .r2-day')], g = document.querySelector(s + ' .r2-days'); return [d[0].innerText.trim().split(/\\s+/).pop(), d.length, getComputedStyle(g).gridTemplateColumns.split(' ').length]; }", el('next'))
        check('R-IV.1661 NEXT %s starts with the %sth and fills the row' % (name, first), got[0] == first and got[1] == got[2], got)
        ctx.close()

    # (b)3 the empty frame, then a good screen kept through "warming" and an error
    pg, ctx, errs = open_page(b, answers(), mode='warming')
    n = pg.evaluate("(s) => [document.querySelectorAll(s + ' .r2-call').length, document.querySelectorAll(s + ' .r2-tile').length, document.querySelector(s).innerText.trim()]", el('home'))
    check('(b)3 before the first good answer: the empty boxes and no words', n == [4, 9, ''], n)
    SERVED['mode'] = 'good'
    pg.clock.run_for(15100)
    pg.wait_for_timeout(400)
    first = text(pg, el('home') + ' .r2-tn')
    check('(b)3 the first good answer fills it', len(first) == 9 and first[0] == '+2.31%', first)
    age = text(pg, '#r2 .r2-agew')
    for mode in ('warming', 'fail'):
        SERVED['mode'] = mode
        pg.clock.run_for(60500)
        pg.wait_for_timeout(400)
        check('(b)3 "%s" does not wipe a drawn screen' % mode, text(pg, el('home') + ' .r2-tn') == first)
    later = text(pg, '#r2 .r2-agew')
    check('(b)3 and its age keeps counting', later != age and later[0].endswith('min'), (age, later))
    check('no page error through warming and failure', not errs, errs)
    ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

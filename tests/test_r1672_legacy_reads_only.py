"""R-IV.1672(b)2 and 1673(f) -- the oldest page (/app/legacy) reads only: no position and no cash is changed there.

Run:  python tests/test_r1672_legacy_reads_only.py

The page is served from this tree with MADE-UP positions, ideas and coins; nothing real is in here,
because the repo is public. Every request that is not a read is written down as the page is used:
Accept on an idea, Dismiss on a coin, a click on a ticker, a click on every balance and cash figure, all
three parts of the page. None of them may write a position or cash, and where a form stood, one line leads
to the new page.
"""
import http.server
import io
import json
import os
import re
import socketserver
import sys
import threading

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
LINE = 'Positions are kept in the new page. Open it'
CASH = 'Cash is kept in the new page. Open it'

fails = []
count = [0]


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(name, ok, got=''):
    count[0] += 1
    say(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ' >> ' + str(got)[:400]))
    if not ok:
        fails.append(name)


# -- made-up answers ----------------------------------------------------------------------------
def position(pid, ticker, **kw):
    return dict({'position_id': pid, 'ticker': ticker, 'status': 'OPEN', 'account': 'ROBINHOOD',
                 'direction': 'LONG', 'asset_type': 'EQUITY', 'structure': 'stock', 'quantity': 12.345,
                 'entry_price': 10.0, 'current_price': 11.0, 'unrealized_pnl': 12.35, 'max_loss': 123.45,
                 'stop_loss': None, 'target_1': None, 'expiry': None, 'dte': None}, **kw)


POSITIONS = [
    position('p1', 'AAAA'),
    position('p2', 'BBBB', asset_type='OPTION', structure='put_debit_spread', quantity=2.0, entry_price=1.1,
             current_price=1.3, long_strike=50.0, short_strike=45.0, long_leg_price=2.0, short_leg_price=0.7,
             expiry='2027-01-15', dte=21, unrealized_pnl=40.0, max_loss=220.0, stop_loss=0.5, target_1=2.5),
    position('p3', 'ETHUSD', asset_class='CRYPTO', quantity=0.25, unrealized_pnl=-3.0),
]
IDEA = {'signal_id': 's1', 'ticker': 'CCCC', 'direction': 'LONG', 'strategy': 'artemis', 'score': 80,
        'entry_price': 20.0, 'stop_loss': 19.0, 'target_1': 22.0, 'timestamp': '2026-12-24T17:00:00Z',
        'asset_class': 'EQUITY', 'signal_category': 'TRADE_SETUP'}
FEED = {'feed_source': 'zeus', 'banner': None, 'total_groups': 1, 'groups': [
    {'ticker': 'CCCC', 'direction': 'LONG', 'group_key': 'CCCC_LONG', 'signal_count': 1,
     'distinct_strategy_count': 1, 'highest_score': 80, 'primary_signal': IDEA, 'signals': [IDEA],
     'newest_at': '2026-12-24T17:00:00Z', 'last_signal_at': '2026-12-24T17:00:00Z'}]}
COIN = {'signal_id': 'c1', 'ticker': 'BTCUSD', 'direction': 'LONG', 'strategy': 'golden_touch', 'score': 95,
        'entry_price': 100.0, 'stop_loss': 90.0, 'target_1': 120.0, 'risk_reward': 2.0,
        'timestamp': None, 'asset_class': 'CRYPTO'}
SUMMARY = {'account_balance': 1000.0, 'cash': 500.0, 'position_value': 500.0, 'position_count': 1,
           'drift_dollars': None, 'drift_basis': 'made up: the stored balance is old', 'unrealized_pnl': 1.0}
BALANCES = [{'account_name': 'Fidelity 401A', 'balance': 70.0}, {'account_name': 'Fidelity 403B', 'balance': 30.0}]

writes = []
#: R-IV.1683(d): the breaker's two buttons are no form of a position. They stay, and nowhere else are they offered.
BREAKER = {'active': True, 'pending_reset': True, 'trigger': 'vix_spike', 'bias_cap': 'MINOR_TORO', 'decay_fade': 0.5}
breaker = {'now': None}


def answer(r):
    q = r.request
    path = re.sub(r'^https?://[^/]+', '', q.url)
    if q.method != 'GET':
        writes.append((q.method, path.split('?')[0]))
        if '/circuit_breaker/' in path:
            breaker['now'] = None
        return r.fulfill(status=200, content_type='application/json',
                         body=json.dumps({'status': 'ok', 'new_status': 'DISMISSED', 'action': 'ACCEPTED'}))
    body = {}
    if path.startswith('/api/auth/session'):
        body = {'authenticated': True}
    elif path.startswith('/api/bias/composite') and breaker['now']:
        body = {'composite_score': 0.2, 'bias_level': 'TORO_MINOR', 'confidence': 'HIGH', 'factors': {},
                'circuit_breaker': breaker['now']}
    elif path.startswith('/api/v2/positions/summary'):
        body = SUMMARY
    elif path.startswith('/api/v2/positions?'):
        body = {'positions': POSITIONS, 'count': len(POSITIONS)}
    elif path.startswith('/api/portfolio/balances'):
        body = BALANCES
    elif path.startswith('/api/portfolio/positions'):
        body = []
    elif path.startswith('/api/trade-ideas/main-feed'):
        body = FEED
    elif path.startswith('/api/signals/active'):
        body = {'status': 'success', 'signals': [dict(COIN, timestamp=NOW)], 'counter_trend_signals': []}
    elif path.startswith('/api/hybrid/price/'):
        body = {'price': 11.0}
    r.fulfill(status=200, content_type='application/json', body=json.dumps(body))


class H(http.server.SimpleHTTPRequestHandler):
    """The same addresses backend/main.py serves: /app/<anything> is index.html, the rest is a file."""

    def log_message(self, *a):
        pass

    def translate_path(self, p):
        p = p.split('?')[0]
        return os.path.join(ROOT, 'index.html' if p.startswith('/app/') else p.lstrip('/'))


class S(socketserver.ThreadingTCPServer):
    daemon_threads = True


srv = S(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d' % srv.server_address[1]

VISIBLE = """(sel) => [...document.querySelectorAll(sel)].filter((e) => {
  const r = e.getBoundingClientRect(), c = getComputedStyle(e);
  return r.width > 1 && r.height > 1 && c.visibility !== 'hidden' && c.display !== 'none' && +c.opacity > 0;
}).map((e) => e.innerText.replace(/\\s+/g, ' ').trim())"""
#: What the page says in its console when a part of it looks for something that is no longer there.
BROKEN = re.compile(r'is not defined|is not a function|Cannot (?:read|set) properties of (?:null|undefined)|'
                    r'^init\w+ failed|missing \)|Unexpected token', re.I)
#: The page's own writes that are not of a position. Nothing else may leave it here.
ALLOWED = {('POST', '/api/v2/positions/mark-to-market'),            # asks the hub for fresh prices, as before
           ('POST', '/api/trade-ideas/group-action'),               # Accept or Pass marks the idea
           ('PATCH', '/api/trade-ideas/c1/status'),                 # Dismiss on a coin
           ('POST', '/webhook/circuit_breaker/accept_reset'),       # the breaker's reset, taken or refused
           ('POST', '/webhook/circuit_breaker/reject_reset')}


def opened(b, path, w=1920, h=1080):
    ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
    pg = ctx.new_page()
    said = []
    pg.on('pageerror', lambda e: said.append(str(e)))
    pg.on('console', lambda m: said.append(m.text) if m.type == 'error' else None)
    pg.on('dialog', lambda d: (said.append('DIALOG ' + d.message), d.dismiss()))
    pg.route(re.compile(r'^https?://(?!127\.0\.0\.1)'), lambda r: r.abort())
    pg.add_init_script("window.TradingView = {widget: function () {}};")      # the chart's own script is not fetched
    pg.route('**/api/**', answer)
    pg.route('**/webhook/**', answer)
    pg.goto(BASE + path, wait_until='domcontentloaded')
    pg.wait_for_timeout(3600)                       # the page starts its panels one by one, up to 1.5 s
    return ctx, pg, said


# -- what the files say ---------------------------------------------------------------------------
HTML = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
JS = io.open(os.path.join(ROOT, 'app.js'), encoding='utf-8-sig').read()
V2 = io.open(os.path.join(ROOT, 'v2.html'), encoding='utf-8').read()
check('one line stands in each of the five places a form started from', HTML.count('class="positions-moved"') == 5,
      HTML.count('class="positions-moved"'))
# R-IV.1684(e): the breaker's reset is taken only on this page, so the way to it stays until the button has a better home
check('the older desktop still leads to this page', V2.count('href="/app/legacy"') == 1, V2.count('href="/app/legacy"'))
check('and its other two links are there', V2.count('class="v2-legacy-link"') == 3)

with sync_playwright() as p:
    b = p.chromium.launch()
    NOW = __import__('datetime').datetime.now(__import__('datetime').timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    ctx, pg, said = opened(b, '/app/legacy')
    cards = pg.evaluate(VISIBLE, '#openPositions .position-card')
    check('the three made-up positions are drawn', len(cards) == 3, cards)
    check('with their size, the fraction included', any('AAAA' in c and '12.345' in c for c in cards), cards)
    check('and with their strikes and their risk', any('50/45' in c and 'Max loss: $220' in c for c in cards), cards)
    check('no card has a button', pg.locator('#openPositions button').count() == 0)
    check('no plus sign in either ledger', pg.locator('.add-position-btn').count() == 0)
    lines = pg.evaluate(VISIBLE, '#hubShell .positions-moved')
    check('the line is read in the account strip, in INSIGHTS and in LEDGER', sorted(lines) == sorted([CASH, LINE, LINE]), lines)
    leads = pg.evaluate("() => [...document.querySelectorAll('.positions-moved a')].map((a) => a.getAttribute('href'))")
    check('it leads to the new page, for cash to its cash tab', sorted(leads) == ['/app#positions'] * 4 + ['/app#positions/cash'], leads)
    check('no window of a form is left in the page', pg.locator(
        '#addToPositionModal, #positionEntryModal, #positionCloseModal, #manualPositionModal, #optionsModalOverlay').count() == 0)

    # the account strip: every figure is read, none of them opens a box, and there is no button in it
    strip = '#portfolio-summary-card '
    pg.locator('#portfolioStripToggle').click()
    pg.wait_for_timeout(200)
    seen = ' '.join(pg.evaluate(VISIBLE, '#portfolio-summary-card'))
    check('the account strip shows its figures', all(x in seen for x in ('$2,100', '$1,000', 'Cash $500', 'Positions $500', '$70', '$30')), seen)
    check('and still says that the stored balance is old', 'made up: the stored balance is old' in seen, seen)
    check('with no button in it', pg.locator(strip + 'button').count() == 0)
    n = 0
    for sel in ('#rhBalance', '#fidelityActiveBalance', '#fidelityRetirementBalance', '#rhDriftBanner', '#rhBreakdown span',
                '#fidActiveBreakdown span', '#fid401aBalance', '#fid403bBalance'):
        for e in pg.locator(strip + sel).all():
            e.click()
            n += 1
    pg.wait_for_timeout(200)
    boxes = pg.evaluate(VISIBLE, '.modal-overlay, .cash-update-modal')
    check('a click on any of them opens nothing', n == 9 and boxes == [] and pg.locator('.cash-update-modal').count() == 0, (n, boxes))
    pg.locator('#portfolioStripToggle').click()

    # an idea can still be marked; nothing opens after it, and no position is written
    pg.locator('.insight-card .insight-compact').first.click()
    pg.wait_for_timeout(200)
    said_before = len(said)
    pg.locator('.insight-card .insight-accept').first.click()
    pg.wait_for_timeout(1200)
    check('Accept marks the idea', ('POST', '/api/trade-ideas/group-action') in writes, writes)
    check('its card leaves the list', pg.locator('.insight-card[data-ticker="CCCC"]').count() == 0)
    check('and no form opens', pg.evaluate(VISIBLE, '.modal-overlay.active, .signal-modal-overlay, .position-modal') == [],
          pg.evaluate(VISIBLE, '.modal-overlay.active, .signal-modal-overlay, .position-modal'))
    # the page tries its live connection again on its own clock; that line in the console is not this click's
    after = [x for x in said[said_before:] if 'WebSocket' not in x]
    check('with nothing broken by it', after == [], after)

    # reading goes on: the ticker still changes the chart, the account tabs still filter, prices refresh
    pg.locator('#openPositions .position-ticker[data-ticker="BBBB"]').click()
    pg.wait_for_timeout(300)
    check('a click on a ticker still brings its chart', pg.evaluate('() => currentSymbol') == 'BBBB', pg.evaluate('() => currentSymbol'))
    pg.locator('.positions-tab[data-account="FIDELITY"]').click()
    pg.wait_for_timeout(200)
    check('the account tabs still filter', pg.locator('#openPositions .position-card').count() == 0)
    pg.locator('.positions-tab[data-account="ALL"]').click()
    pg.locator('#positionsRefreshBtn').click()
    pg.wait_for_timeout(600)
    check('and refresh still draws them', pg.locator('#openPositions .position-card').count() == 3)

    # the coins' part of the page
    pg.locator('#modeCryptoBtn').click()
    pg.wait_for_timeout(900)
    lines = pg.evaluate(VISIBLE, '#cryptoShell .positions-moved')
    check('the line is read in both panels of the coins', lines == [LINE, LINE], lines)
    check('the coin that is held is listed', any('ETHUSD' in c for c in pg.evaluate(VISIBLE, '.crypto-position-card')),
          pg.evaluate(VISIBLE, '.crypto-position-card'))
    coin = pg.evaluate(VISIBLE, '.crypto-signal-card .action-btn')
    check('a coin idea can be dismissed and no longer accepted', len(coin) == 1 and 'Dismiss' in coin[0], coin)
    if coin:
        pg.locator('.crypto-signal-card .dismiss-btn').first.click()
        pg.wait_for_timeout(500)
    check('Dismiss still marks it', ('PATCH', '/api/trade-ideas/c1/status') in writes, writes)

    # the Abacus part, which the new look's ABACUS button leads to
    pg.locator('#modeAnalyticsBtn').click()
    pg.wait_for_timeout(1500)
    check('the Abacus part still opens', pg.evaluate("() => !document.getElementById('analyticsShell').hidden && !!window.analyticsUtils"))
    broken = [s for s in said if BROKEN.search(s)]
    check('nothing on the page looks for a part that is gone', broken == [], broken)
    ctx.close()

    ctx, pg, said = opened(b, '/app/analytics')
    check('/app/analytics opens on the Abacus part', pg.evaluate("() => document.body.dataset.mode") == 'analytics')
    check('with nothing broken there', [s for s in said if BROKEN.search(s)] == [], [s for s in said if BROKEN.search(s)])
    ctx.close()

    # the breaker's reset, on a desktop and at a phone's width: the only place where it can be accepted
    for w, h in ((1920, 1080), (360, 780)):
        for button, sent in (('#cbAcceptReset', 'accept_reset'), ('#cbRejectReset', 'reject_reset')):
            breaker['now'], n = dict(BREAKER), len(writes)
            ctx, pg, said = opened(b, '/app/legacy', w, h)
            words = pg.evaluate(VISIBLE, '#cbPendingResetBanner')
            check('%d wide: a breaker that may be reset asks for it' % w, len(words) == 1 and 'VIX SPIKE' in words[0]
                  and 'Accept Reset' in words[0] and 'Keep Active' in words[0], words)
            pg.locator(button).click()
            pg.wait_for_timeout(700)
            check('%d wide: %s is sent, once, and the box closes' % (w, sent),
                  writes[n:].count(('POST', '/webhook/circuit_breaker/' + sent)) == 1 and
                  [x for x in writes[n:] if 'circuit_breaker' in x[1]] == [('POST', '/webhook/circuit_breaker/' + sent)] and
                  pg.evaluate(VISIBLE, '#cbPendingResetBanner') == [], writes[n:])
            ctx.close()

    # at a phone's width. The page itself is wider than a phone (490 px, as it was before), so what is
    # measured is the words, not the box they stand in.
    ctx, pg, said = opened(b, '/app/legacy', 360, 780)
    words = pg.evaluate("""() => [...document.querySelectorAll('#hubShell .positions-moved')].map((e) => {
        const g = document.createRange(); g.selectNodeContents(e); const r = g.getBoundingClientRect();
        return [Math.round(r.left), Math.round(r.right), Math.round(r.height)]; })""")
    check('the words of the line fit a phone, in one line', len(words) == 3 and
          all(0 <= l and r <= 360 and 10 < h < 30 for l, r, h in words), words)
    check('and they make the page no wider than it was', pg.evaluate('() => document.documentElement.scrollWidth') <= 490,
          pg.evaluate('() => document.documentElement.scrollWidth'))
    ctx.close()
    b.close()

check('the only requests that were not reads are the ones allowed', set(writes) <= ALLOWED, sorted(set(writes) - ALLOWED))
check('and the check did see each of them', set(writes) == ALLOWED, sorted(ALLOWED - set(writes)))
say('%d checks, %d failed' % (count[0], len(fails)))
sys.exit(1 if fails else 0)

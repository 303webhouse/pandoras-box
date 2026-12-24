"""R-IV.1601(c) -- the phone's weekend wording, from the Sunday walk (report 1137Z).

Rules (each has a check):
  1. When the newest completed session (data_freshness.last_settled_session) is newer than the
     newest settled bar, the regime cards on Home and Market say "Settled through Thu 12/3. Fri 12/4
     settles Mon night.", put the 200-day sentence in the past tense with its day, and add ONE line
     computed from two numbers the phone already reads (ma200_row.ma and the strip's SPY close),
     marked unsettled. Settled again: none of that, present tense. A strip that cannot be trusted
     gives no computed line, never a guess. Two unsettled sessions say so.
  2. Home's SPY chip carries its own day ("Fri"), or "today" in the session.
  3. Market closed: the fear price says the close its figures come from, not "0 min old".
  4. Market closed: Breadth and Themes say "market closed", not "has stopped moving", not amber.
     In the session the old wording stays. A reading sessions behind stays amber.
  5. Market closed: Movers shows its last list, dimmed, with its age; in the session a degraded
     movers read is still NO DATA. Sectors vs SPY says CLOSED, not "unavailable".
  6. The Curve's date line is the spread's own date; USD Carry names only what it shows.
  7. Reload is drawn centred, like Classic view.
  R-IV.1602(c): stocks trade 23 hours a day from 12-06 21:00 ET, so the phone never says "market
  closed": stock and index cards say "Regular session closed", the options cards "Options closed ·
  reopen 9:30 ET".

Run:  python tests/test_r1601_phone_weekend.py
The payloads are made-up shapes of the routes; the prices are public index prices, nothing about the book.
"""
import json
import os
import threading
import time
import http.server
import socketserver
from datetime import datetime, timezone, timedelta

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:400] if x and not c else ''))
    if not c:
        fails.append(n)


NOW = datetime.now(timezone.utc)
FRI_CLOSE = '2026-12-04T20:59:52+00:00'      # Fri 15:59:52 ET
MON_MID = '2026-12-07T16:00:00+00:00'        # Mon 11:00 ET


def strategy(newest='2026-12-03', last='2026-12-04', lag=1, ma=734.43, stale=False, settles_on=None):
    row = {'available': True, 'side': 'ABOVE', 'since': '2026-12-01', 'sessions': 3, 'pct': 0.6, 'close': 739.18}
    if ma is not None:
        row['ma'] = ma
    fr = {'stale': stale, 'newest_bar': newest, 'last_settled_session': last, 'lag_sessions': lag}
    if settles_on is not None:
        fr['settles_on'] = settles_on      # build 16: the server's own answer (R-IV.1604(c)1)
    return {'available': True, 'regime_key': 'correction', 'regime_label': 'CORRECTION', 'settled_close': newest,
            'data_freshness': fr,
            'ma200_row': row}


def strip(session='closed', as_of=FRI_CLOSE, extra=728.31, prior=739.18, value=-1.471, degraded=False,
          incoherent=(), flat=False):
    rows = [{'symbol': 'SPY', 'kind': 'index', 'value': value, 'extra': extra, 'prior_close': prior, 'as_of': as_of},
            {'symbol': 'QQQ', 'kind': 'index', 'value': -2.608, 'extra': 654.63, 'prior_close': 672.16, 'as_of': as_of},
            {'symbol': 'IWM', 'kind': 'index', 'value': -0.31, 'extra': 275.86, 'prior_close': 276.71, 'as_of': as_of}]
    return {'indices': rows, 'incoherent': list(incoherent), 'as_of': as_of, 'data_age_seconds': 175000,
            'degraded': degraded, 'flatline': flat, 'market_session': session}


def divergence(session='closed'):
    if session == 'regular':
        return {'as_of': MON_MID, 'data_age_seconds': 60, 'degraded': False, 'flatline': False, 'market_session': 'regular',
                'sectors': [{'symbol': s, 'series': [{'ts': MON_MID, 'value': v}]} for s, v in (('XLK', -0.5), ('XLE', 0.4))]}
    return {'as_of': None, 'data_age_seconds': None, 'degraded': True, 'flatline': False, 'market_session': session,
            'sectors': None}


def fear():
    return {'live': True, 'headline': 'PREMIUM CHEAP', 'headline_lean': 'notable',
            'headline_basis': 'implied under realized by 9.2 points, 2 of 3 indices',
            'gaps': [{'ticker': 'SPY', 'pts': -6.0}, {'ticker': 'QQQ', 'pts': -12.5}, {'ticker': 'IWM', 'pts': None}],
            'curve': {'label': 'UPWARD'}, 'skew': {'pct_label': '84th'},
            'expected_move': {'available': True, 'value': '$16', 'days': '5d', 'approx': True},
            'settled_close': '2026-12-04', 'as_of': NOW.isoformat()}


def crowd():
    return {'headline': 'CROWD BULLS CROWDED', 'headline_lean': 'notable', 'headline_basis': '1 at a bulls-crowded extreme',
            'rows': [{'key': 'FUTURES', 'value': 'net -266,421', 'pct': 96, 'pct_label': '96th', 'as_of': '2026-12-01'},
                     {'key': 'PUT/CALL', 'sub': 'UW FLOW 5D', 'value': '0.87', 'pct': 15, 'pct_label': '15th'}],
            'as_of': NOW.isoformat(), 'degraded': []}


def breadth(lag=0, flat=True):
    return {'regime_label': 'RISK-OFF',
            'breadth': {'total': 247, 'up_3': 9, 'down_3': 133, 'new_high_20d': 21, 'new_high_52w': 5,
                        'new_low_20d': 11, 'new_low_52w': 6, 'pct_above_50dma': 26.3, 'pct_above_200dma': 28.0,
                        'pct_above_20dma': 51.0},
            'anchor_lag': {'metrics_date': '2026-12-04', 'sessions_behind': lag},
            'degraded_reason': None, 'metrics_date': '2026-12-04', 'as_of': '2026-12-05T02:34:07+00:00',
            'degraded': False, 'flatline': flat}


def movers(session='closed', degraded=True):
    row = lambda side, i, t, p: {'side': side, 'rank': i + 1, 'ticker': t, 'pct': p, 'price': 10.0, 'theme': None}
    return {'gainers': [row('gainer', 0, 'ATRC', 23.74), row('gainer', 1, 'S', 20.15)],
            'losers': [row('loser', 0, 'CBRS', -17.85)],
            'as_of': '2026-12-04T20:58:31+00:00', 'data_age_seconds': 176000, 'degraded': degraded, 'flatline': False,
            'market_session': session}


def themes(flat=True):
    return {'themes': [{'theme': 'Quantum', 'rank': 1, 'status': 'DOMINANT', 'score': 85, 'score_1d_delta': -7.7}],
            'count': 21, 'date': '2026-12-04', 'as_of': '2026-12-05T02:34:07+00:00', 'degraded': False, 'flatline': flat}


def yc():
    tn = lambda n, lvl: {'tenor': n, 'level_pct': lvl, 'as_of': '2026-12-03', 'change_bp': 1.0, 'month_ago_pct': None}
    return {'as_of': '2026-12-03', 'as_of_spreads': '2026-12-04',
            'tenors': [tn('3M', 4.34), tn('2Y', 4.86), tn('5Y', 4.92), tn('10Y', 5.08), tn('30Y', 5.42)],
            'spreads': {'2s10s': {'bp': 22.0, 'as_of': '2026-12-04', 'change_bp': 0.0, 'spark': [30, 25, 22]},
                        '3m10s': {'bp': 67.0, 'as_of': '2026-12-04', 'change_bp': -7.0, 'spark': [70, 67]}},
            'shape': {'word': 'FLAT', 'basis': '2s10s 22bp, under the 25bp flat threshold'}, 'intraday': {'tenors': {}}}


def fx():
    return {'fx': [{'symbol': 'DXY', 'day_change_pct': -0.15, 'level': 104.89, 'series': []},
                   {'symbol': 'USDJPY', 'day_change_pct': 0.06, 'level': 160.67, 'series': []}],
            'as_of': FRI_CLOSE, 'data_age_seconds': 175000, 'degraded': False, 'flatline': False, 'market_session': 'closed'}


ROUTES = (('regime-strategy', '/api/stable/regime-strategy'), ('index-strip', '/api/stable/index-strip'),
          ('sector-divergence', '/api/stable/sector-divergence'), ('fear', '/api/fear-price'), ('crowd', '/api/crowd'),
          ('movers', '/api/stable/movers'), ('themes', '/api/stable/themes'), ('breadth', '/api/stable/regime'),
          ('yc', '/api/yield-curve'), ('fx', '/api/stable/fx'), ('tide', '/api/board/tide'))
STATE = {}


def route(r):
    u = r.request.url.split('?')[0]
    if STATE.get('slow_strip') and u.endswith('/api/stable/index-strip'):
        return r.continue_()          # to the local server, which answers it 1.5 s late (H.do_GET)
    for key, path in ROUTES:
        if u.endswith(path):
            body = STATE.get(key)
            if body is None:
                return r.fulfill(status=500, content_type='application/json', body='{}')
            return r.fulfill(status=200, content_type='application/json', body=json.dumps(body))
    if '/api/layout' in u:
        return r.fulfill(status=200, content_type='application/json', body=json.dumps({'layout': [], 'updated_at': None}))
    return r.fulfill(status=401 if '/api/event-strip' in u or '/api/flow/radar' in u else 404,
                     content_type='application/json', body='{}')


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)

    def do_GET(self):
        # The strip answered late, so the other screens' reads arrive first (scenario H).
        if self.path.split('?')[0] == '/api/stable/index-strip':
            time.sleep(1.5)
            body = json.dumps(STATE.get('index-strip')).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

HOME = "() => (document.querySelector('#pv2 [data-pv2-home=market]') || {}).innerText || ''"
HOME_FEAR = "() => (document.querySelector('#pv2 [data-pv2-home=fear]') || {}).innerText || ''"
SCREEN = """n => Array.from(document.querySelectorAll('#pv2 .pv2-screen[data-pv2-n="' + n + '"] .pv2-card'))
  .map(c => ({text: c.innerText, stale: c.classList.contains('pv2-stale'),
              amber: !!c.querySelector('.pv2-staleage')}))"""


def load(b, **state):
    STATE.clear()
    STATE.update(state)
    ctx = b.new_context(viewport={'width': 375, 'height': 812}, is_mobile=True, has_touch=True)
    ctx.route('**/api/**', route)
    ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + 'v2.html?phone=old', wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
    pg.wait_for_timeout(3000)
    return ctx, pg, errs


def card(cards, label):
    for c in cards:
        if c['text'].strip().upper().startswith(label):
            return c
    return {'text': '', 'stale': None, 'amber': None}


WEEKEND = dict(**{'regime-strategy': strategy(), 'index-strip': strip(), 'sector-divergence': divergence()},
               fear=fear(), crowd=crowd(), movers=movers(), themes=themes(), breadth=breadth(), yc=yc(), fx=fx(),
               tide={'tide': None, 'as_of': None, 'data_age_seconds': None, 'degraded': True, 'market_session': 'closed'})

SETTLED = 'Settled through Thu 12/3. Fri 12/4 settles Mon night.'
PAST = 'At the Thu 12/3 close, SPY was above its 200-day line for 3 sessions.'
SINCE_FRI = 'Since then: SPY closed Fri 12/4 at 728.31, about 0.8% BELOW that line (not yet settled).'

with sync_playwright() as p:
    b = p.chromium.launch()

    # A. The weekend of the walk: settled through Thu, Fri closed below the line, market closed.
    ctx, pg, errs = load(b, **WEEKEND)
    home = pg.evaluate(HOME)
    check('A home: the 200-day sentence in the past tense, with its day', PAST in home, home)
    check('A home: settled through Thu, Fri settles Mon night', SETTLED in home, home)
    check('A home: the since line from ma 734.43 and the strip\'s 728.31', SINCE_FRI in home, home)
    check('A home: no present-tense "SPY is above"', 'SPY is above' not in home, home)
    check('A home: the SPY chip carries its own day', 'SPY −1.47% Fri' in home, home)
    check('A home: the age line names the regime', 'regime as of the close of Thu, 12/3' in home, home)
    mkt = pg.evaluate(SCREEN, 1)
    reg = card(mkt, 'THE MARKET')['text']
    check('A market: the same three lines', PAST in reg and SETTLED in reg and SINCE_FRI in reg, reg)
    check('A market: the 200-day figure names its day', 'SPY vs its 200-day, Thu 12/3' in reg, reg)
    sec = card(mkt, 'SECTORS VS SPY')['text']
    check('A sectors: regular session closed, not unavailable',
          'NO READING' in sec and 'Regular session closed · the sectors read again at 9:30 ET.' in sec
          and 'unavailable' not in sec, sec)
    hf = pg.evaluate(HOME_FEAR)
    check('A home fear: the close its figures come from, options closed',
          "as of Fri 12/4's close · Options closed · reopen 9:30 ET" in hf and 'min old' not in hf, hf)
    fr = pg.evaluate(SCREEN, 3)
    fc = card(fr, 'FEAR PRICE')['text']
    check('A fear card: the close, not the fetch age, options closed',
          "as of Fri 12/4's close · Options closed · reopen 9:30 ET" in fc and 'min old' not in fc, fc)
    cc = card(fr, 'CROWD')['text']
    check('A crowd card: regular session closed, not the fetch age', 'Regular session closed' in cc and 'min old' not in cc, cc)
    br = pg.evaluate(SCREEN, 4)
    bc, mc, tc = card(br, 'BREADTH'), card(br, 'MOVERS'), card(br, 'THEMES')
    check('A breadth: regular session closed, not "stopped moving", not amber',
          'Regular session closed' in bc['text'] and 'stopped moving' not in bc['text'] and not bc['stale'] and not bc['amber'], bc)
    check('A themes: regular session closed, not "stopped moving", not amber',
          'Regular session closed' in tc['text'] and 'stopped moving' not in tc['text'] and not tc['stale'] and not tc['amber'], tc)
    check('A movers: the last list shown, dimmed, with its age',
          'ATRC' in mc['text'] and 'NO DATA' not in mc['text'] and mc['stale'] and ' h old' in mc['text']
          and 'Regular session closed, the last list' in mc['text'], mc)
    fl = pg.evaluate(SCREEN, 2)
    check('A tide: options closed, reopen 9:30 ET', 'Options closed · reopen 9:30 ET' in card(fl, 'MARKET TIDE')['text'], fl)
    allt = pg.evaluate("() => document.getElementById('pv2').innerText")
    check('A R-IV.1602(c): the phone never says "market closed"', 'market closed' not in allt.lower(),
          [l for l in allt.splitlines() if 'market closed' in l.lower()])
    bd = pg.evaluate(SCREEN, 7)
    cv = card(bd, 'THE CURVE')['text']
    check('A curve: the spread\'s own date', "FRED's 2s10s series, as of Fri, 12/4" in cv, cv)
    fxc = card(bd, 'USD CARRY')['text']
    check('A carry: names only what it shows', 'The dollar index, with USDJPY.' in fxc and 'AUD/JPY' not in fxc, fxc)
    rl = pg.evaluate("""() => { const r = document.querySelector('#pv2 .pv2-reload'), c = document.querySelector('#pv2 .pv2-classic');
      const s = getComputedStyle(r); return {ta: s.textAlign, jc: s.justifyContent, rw: Math.round(r.getBoundingClientRect().width),
      cw: Math.round(c.getBoundingClientRect().width)}; }""")
    check('A reload: centred and as wide as Classic view',
          rl['ta'] == 'center' and rl['jc'] == 'center' and abs(rl['rw'] - rl['cw']) <= 1, rl)
    check('A no page errors', not errs, errs)
    ctx.close()

    # B. Monday in the session: the since line reads the strip's prior close (Friday's), the chip says today,
    #    and the in-session wording stays (degraded movers = NO DATA, flatlined breadth = amber).
    st = dict(WEEKEND, **{'index-strip': strip(session='regular', as_of=MON_MID, extra=725.0, prior=728.08, value=-0.42),
                          'sector-divergence': divergence('regular'),
                          'movers': movers(session='regular'), 'breadth': breadth(flat=True), 'themes': themes(flat=True)})
    ctx, pg, errs = load(b, **st)
    home = pg.evaluate(HOME)
    check('B home: still settled through Thu', SETTLED in home, home)
    check('B home: the since line uses Friday\'s close from prior_close, not the live price',
          'Since then: SPY closed Fri 12/4 at 728.08, about 0.9% BELOW that line (not yet settled).' in home
          and '725.00' not in home, home)
    check('B home: the chip says today', 'SPY −0.42% today' in home, home)
    br = pg.evaluate(SCREEN, 4)
    check('B movers: degraded in the session is still NO DATA', 'NO DATA' in card(br, 'MOVERS')['text'], card(br, 'MOVERS'))
    bc = card(br, 'BREADTH')
    check('B breadth: a flatline in the session keeps the old amber words',
          'the feed has stopped moving' in bc['text'] and bc['amber'], bc)
    hf = pg.evaluate(HOME_FEAR)
    check('B home fear: the close words only when closed', "'s close" not in hf, hf)
    check('B no page errors', not errs, errs)
    ctx.close()

    # C. Settled: no settled line, no since line, present tense.
    ctx, pg, errs = load(b, **dict(WEEKEND, **{'regime-strategy': strategy(newest='2026-12-04', last='2026-12-04', lag=0)}))
    home = pg.evaluate(HOME)
    check('C settled: present tense, no settled or since line',
          'SPY is above its 200-day line for 3 sessions.' in home and 'Settled through' not in home
          and 'Since then' not in home, home)
    check('C no page errors', not errs, errs)
    ctx.close()

    # D. Two unsettled sessions: named by the count and the newest day.
    ctx, pg, errs = load(b, **dict(WEEKEND, **{
        'regime-strategy': strategy(newest='2026-12-03', last='2026-12-07', lag=2),
        'index-strip': strip(session='closed', as_of='2026-12-07T21:00:00+00:00', extra=726.0, prior=728.08)}))
    home = pg.evaluate(HOME)
    check('D lag 2: count and newest day',
          'Settled through Thu 12/3. 2 sessions since, through Mon 12/7, are not settled yet.' in home, home)
    check('D lag 2: the since line is the newest close', 'Since then: SPY closed Mon 12/7 at 726.00' in home, home)
    ctx.close()

    # E. A strip that cannot be trusted gives no computed line; the settled line stays.
    for name, s in (('degraded', strip(degraded=True)), ('incoherent SPY', strip(incoherent=('SPY',))),
                    ('flatlined', strip(flat=True))):
        ctx, pg, errs = load(b, **dict(WEEKEND, **{'index-strip': s}))
        home = pg.evaluate(HOME)
        check('E %s strip: settled line, no since line' % name, SETTLED in home and 'Since then' not in home, home)
        ctx.close()

    # F. No 200-day level in the regime read: no since line.
    ctx, pg, errs = load(b, **dict(WEEKEND, **{'regime-strategy': strategy(ma=None)}))
    home = pg.evaluate(HOME)
    check('F no ma: settled line, no since line', SETTLED in home and 'Since then' not in home, home)
    ctx.close()

    # H. The strip answers LAST (seen live 12-06 22:30Z): the closed-session words still reach every
    #    card that uses them, because those screens wait for the strip read.
    ctx, pg, errs = load(b, slow_strip=True, **WEEKEND)
    br = pg.evaluate(SCREEN, 4)
    bc, tc = card(br, 'BREADTH'), card(br, 'THEMES')
    check('H slow strip: breadth says regular session closed, not stopped moving',
          'Regular session closed' in bc['text'] and 'stopped moving' not in bc['text'] and not bc['amber'], bc)
    check('H slow strip: themes says regular session closed, not stopped moving',
          'Regular session closed' in tc['text'] and 'stopped moving' not in tc['text'] and not tc['amber'], tc)
    hf = pg.evaluate(HOME_FEAR)
    check('H slow strip: home fear dated by its close', "as of Fri 12/4's close" in hf, hf)
    check('H slow strip: home still carries the since line', SINCE_FRI in pg.evaluate(HOME), pg.evaluate(HOME))
    check('H no page errors', not errs, errs)
    ctx.close()

    # I. Build 16 (R-IV.1604(c)1): the server says when. With data_freshness.settles_on the line
    #    reads it -- a Saturday or Monday MORNING pass, or a Tuesday after a Monday holiday --
    #    and only without it falls back to the phone's own next-weekday-night guess (scenario A).
    for words in ('Mon morning', 'Sat morning', 'Tue morning', 'Tue night'):
        so = {'at': '2026-12-07T08:45:00-05:00', 'kind': 'preopen', 'day': '2026-12-07', 'words': words}
        ctx, pg, errs = load(b, **dict(WEEKEND, **{'regime-strategy': strategy(settles_on=so)}))
        home = pg.evaluate(HOME)
        want = 'Settled through Thu 12/3. Fri 12/4 settles %s.' % words
        check('I settles_on "%s": the line reads the server' % words,
              want in home and 'settles Mon night' not in home, home)
        ctx.close()
    ctx, pg, errs = load(b, **dict(WEEKEND, **{'regime-strategy': strategy(settles_on={'words': ''})}))
    home = pg.evaluate(HOME)
    check('I an empty settles_on falls back to the phone\'s own guess', SETTLED in home, home)
    check('I no page errors', not errs, errs)
    ctx.close()

    # G. A breadth reading sessions behind stays amber even with the market closed.
    ctx, pg, errs = load(b, **dict(WEEKEND, breadth=breadth(lag=1)))
    bc = card(pg.evaluate(SCREEN, 4), 'BREADTH')
    check('G breadth behind: amber with its session count', bc['amber'] and '1 session old' in bc['text'], bc)
    ctx.close()

    b.close()

srv.shutdown()
say('%d checks failed' % len(fails) if fails else 'ALL PASS')
raise SystemExit(1 if fails else 0)

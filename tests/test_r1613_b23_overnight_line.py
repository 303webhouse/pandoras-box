"""R-IV.1613(c)/(f) -- build 23: the overnight line, at 1280 and 375 px, with the clock in each session.

Run:  python tests/test_r1613_b23_overnight_line.py

EVERY FIXTURE IS INVENTED (the repo is public). The served answer is produced by the backend's own
`overnight_line.payload()` from made-up rows, so the page is tested against what the server writes.
The browser clock is SET, never waited for.
"""
import io
import json
import os
import re
import sys
import threading
import http.server
import socketserver
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, 'frontend')
sys.path.insert(0, os.path.join(REPO, 'backend'))
from stable_engine import overnight_line as ol  # noqa: E402

ET = ZoneInfo('America/New_York')
fails = []


def say(*p):
    print(' '.join(str(x) for x in p).encode('ascii', 'replace').decode('ascii'))


def check(n, c, x=''):
    say(('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:400] if x and not c else ''))
    if not c:
        fails.append(n)


def at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET).astimezone(timezone.utc)


def rows_at(now, base_day):
    """SPY fresh, QQQ a failed read, IWM 22 minutes old."""
    def r(sym, last, base, age_min=1, reason=None):
        return {'symbol': sym, 'read_at': now, 'last': last, 'base': base,
                'pct': None if last is None else round((last / base - 1) * 100, 4),
                'base_date': base_day, 'last_trade_at': now - timedelta(minutes=age_min), 'reason': reason}
    return [r('SPY', 100.0, 100.4), r('QQQ', None, 200.0, reason='the vendor sent no reading'),
            r('IWM', 50.5, 50.0, age_min=22)]


CASES = [
    ('regular', at(2026, 12, 10, 10, 0), None),
    ('pre_market', at(2026, 12, 10, 8, 0), date(2026, 12, 9)),
    ('after_hours', at(2026, 12, 9, 17, 0), date(2026, 12, 9)),
    ('overnight', at(2026, 12, 10, 2, 14), date(2026, 12, 9)),
    ('closed', at(2026, 12, 12, 12, 0), None),
]
STATE = {}


def route(r):
    u = r.request.url

    def j(o, code=200):
        r.fulfill(status=code, content_type='application/json', body=json.dumps(o, default=str))
    if '/api/stable/overnight-line' in u:
        return j(STATE['ol'])
    s = STATE['session']
    if '/api/stable/index-strip' in u:
        vals = {'SPY': -0.4, 'QQQ': -0.5, 'IWM': 0.3, 'DIA': 0.1, 'RSP': 0.2, 'SMH': -1.0}
        return j({'indices': [{'symbol': k, 'kind': 'index', 'value': v, 'as_of': '2026-12-09T21:00:00Z'} for k, v in vals.items()],
                  'incoherent': [], 'as_of': '2026-12-09T21:00:00Z', 'data_age_seconds': 600, 'degraded': False,
                  'flatline': False, 'market_session': s, 'session': 'open' if s == 'regular' else 'closed'})
    if '/api/stable/futures' in u:
        return j({'futures': [], 'etfs': [], 'market_session': s, 'session': 'closed'})
    if '/api/layout' in u:
        return j({'layout': [], 'updated_at': None})
    return j({}, 404)


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        path = p.split('?')[0].lstrip('/')
        return os.path.join(ROOT, 'v2.html' if path in ('', 'app') else path)


srv = socketserver.TCPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/' % srv.server_address[1]

DESK = """() => { const e = document.getElementById('overnightLine'); if (!e) return null;
  return { hidden: e.hidden, cells: [...e.querySelectorAll('.ol-cell')].map(c => ({ t: c.textContent, s: c.dataset.ol,
    dim: parseFloat(getComputedStyle(c).opacity) < 1, why: c.title || '' })) }; }"""
PHONE = """() => [...document.querySelectorAll('#pv2 .pv2-ol')].map(c => ({ t: c.textContent, s: c.dataset.pv2Ol,
  dim: c.classList.contains('pv2-dimmed'), home: !!c.closest('[data-pv2-home="market"]'), why: c.title || '' }))"""

with sync_playwright() as p:
    b = p.chromium.launch()
    for w, h in ((1280, 900), (375, 812)):
        for session, now, base_day in CASES:
            STATE.clear()
            STATE['session'] = session
            STATE['ol'] = ol.payload(now, rows=rows_at(now, base_day) if base_day else [])
            ctx = b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 500, has_touch=w < 500)
            ctx.clock.set_fixed_time(now)
            ctx.route('**/api/**', route)
            ctx.route('**/stable_digest.md', lambda r: r.fulfill(status=404, body=''))
            pg = ctx.new_page()
            errs = []
            pg.on('pageerror', lambda e: errs.append(str(e)))
            pg.goto(BASE + 'v2.html' + ('?phone=old' if w < 769 else '?wide=old'), wait_until='domcontentloaded')      # the look before R-IV.1641(b)'s default
            pg.wait_for_timeout(3000)
            tag = '%d %s' % (w, session)
            word = ol.SESSION_WORD.get(session, '')
            if w > 500:
                d = pg.evaluate(DESK)
                if session == 'regular':
                    check(tag + ': the line is hidden in the regular session', d and d['hidden'], d)
                elif session == 'closed':
                    check(tag + ': closed says so with the next session', d and not d['hidden'] and
                          [c['t'] for c in d['cells']] == ['Closed · overnight opens Sun 12/13 9:00 PM ET'], d)
                else:
                    t = [c['t'] for c in d['cells']] if d else []
                    check(tag + ': three lines, SPY first, in the ruling\'s form',
                          len(t) == 3 and re.match(r'^%s · SPY 100\.00 · −0\.4%% vs Wed close · \d{1,2}:\d{2} (AM|PM) ET$' % word, t[0]), t)
                    check(tag + ': a failed read says NO READING with its reason',
                          d['cells'][1]['t'] == '%s · QQQ NO READING' % word and 'vendor' in d['cells'][1]['why'], d['cells'][1])
                    check(tag + ': a price over 15 minutes old is dimmed with its age',
                          d['cells'][2]['dim'] and d['cells'][2]['t'].endswith('22 min old') and not d['cells'][0]['dim'], d['cells'])
            else:
                c = pg.evaluate(PHONE)
                card = [x for x in c if not x['home']]
                home = [x for x in c if x['home']]
                if session == 'regular':
                    check(tag + ': no line on the phone in the regular session', c == [], c)
                elif session == 'closed':
                    check(tag + ': the INDEXES card and Home say closed with the next session',
                          [x['t'] for x in card] == ['Closed · overnight opens Sun 12/13 9:00 PM ET'] and len(home) == 1, c)
                else:
                    check(tag + ': the INDEXES card carries the three lines',
                          len(card) == 3 and card[0]['t'].startswith(word + ' · SPY 100.00 · −0.4% vs Wed close'), card)
                    check(tag + ': stale is dimmed, a failed read says NO READING',
                          card[2]['dim'] and card[2]['t'].endswith('22 min old') and card[1]['t'].endswith('QQQ NO READING'), card)
                    check(tag + ': Home\'s Market card carries the SPY line only',
                          len(home) == 1 and ' SPY 100.00 ' in home[0]['t'], home)
                    sw = pg.evaluate("() => document.documentElement.scrollWidth")
                    check(tag + ': nothing runs off the 375 px screen', sw <= 375, sw)
            check(tag + ': no page error', not errs, errs)
            ctx.close()
    b.close()

srv.shutdown()
say('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

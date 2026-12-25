"""R-IV.1674: the five cards on the page. REPORTS, PLAN, VOLUME for the time of day, VALUE of the last five days,
and the report line on one position. (The fifth, the rare alarms, is a push: backend/tests/test_phone_five_r1674.py.)

Run:  python tests/test_r1674_five_cards.py

EVERY FIGURE IS MADE UP (the repo is public): the names, the levels and the dates of the plan as well.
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

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.path.dirname(HERE), 'frontend')
src = open(os.path.join(HERE, 'test_r1646_phone_next_states.py'), encoding='utf-8').read()      # its made-up answers and measures
ns = {'copy': copy, 'AT': '2026-12-16T17:58:00+00:00', 'OLD': '2026-12-16T15:12:00+00:00'}
exec(src[src.index('def tile('):src.index('def set_state(')], ns)
exec(src[src.index('WIDE = """'):src.index('def rgb(')], ns)
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc)
LIME, RED, TEAL, AMBER, GREY = 'rgb(124, 255, 107)', 'rgb(255, 92, 51)', 'rgb(20, 184, 166)', 'rgb(245, 165, 36)', 'rgb(139, 152, 173)'
fails = []


def check(n, c, x=''):
    print((('PASS ' if c else 'FAIL ') + n + (' >> ' + str(x)[:500] if x != '' and not c else '')).encode('ascii', 'replace').decode('ascii'))
    if not c:
        fails.append(n)


def level(s, now, days, **kw):
    return dict({'symbol': s, 'state': 'ok', 'word': 'IN VALUE', 'now': now, 'y_low': now - 9, 'y_high': now + 6, 'val': now - 4, 'vah': now + 3, 'poc': now, 'close': now + 1,
                 'on_low': now - 2, 'on_high': now + 2, 'range_used_pct': 86, 'first_hour': 'BROKE DOWN', 'as_of': '2026-12-16T17:58:00+00:00', 'value_days': days}, **kw)


def five(*pairs):
    return [{'date': '2026-12-%02d' % (9 + i), 'val': p and p[0], 'vah': p and p[1]} for i, p in enumerate(pairs)]


def report(day, when, s, priced, usual):
    return {'date': '2026-12-%02d' % day, 'when': when, 'symbol': s, 'priced_pct': priced, 'usual_pct': usual}


def answers():
    a = ns['answers']()
    a['screens']['levels']['rows'] = [level('SPY', 612.4, five((596, 602), (598, 604), (601, 607), (600, 605), (604, 611)), volume_x=1.42),
                                      level('QQQ', 531.1, five((524, 531), (521, 529), None, (520, 527), (519, 530)), volume_x=0.62),
                                      level('IWM', 231.8, five((228, 231), (229, 232), (229, 232), (231, 234), (230, 233)), volume_x=1.0)]
    a['screens']['next']['reports'] = {'state': 'ok', 'rows': [report(17, 'AM', 'AAAAA', 12.4, 6.1), report(17, 'PM', 'BBB', 3.0, 3.1), report(18, None, 'CCC', None, 4.0),
                                                               report(21, 'PM', 'DDD', 2.0, None), report(22, 'AM', 'BRK.B', 2.0, 4.0), report(23, 'AM', 'FFF', 5.0, 4.9), report(23, 'AM', 'GGG', 5.0, 4.9)]}
    return a


PLAN = {'state': 'ok', 'symbol': 'SPY', 'now': 612.4, 'levels': [{'price': 700, 'done': True}, {'price': 580, 'done': False}, {'price': 440, 'done': False}],
        'buys': [{'date': '2026-12-11', 'share': '1/8', 'done': True, 'soon': False}, {'date': '2026-12-18', 'share': '1/4', 'done': False, 'soon': True}, {'date': '2027-02-10', 'share': 'half left', 'done': False, 'soon': False}]}


def book(plan=PLAN, rep=None):
    piece = {'id': 1, 'held': 2, 'average': 1.0, 'since': '2026-12-01', 'pnl': 40, 'pnl_pct': 9.0}
    ln = {'id': 'L1', 'kind': 'option', 'ticker': 'DDD', 'what': '200/190 P', 'account': 'THREE', 'held': 2, 'expiry': '2027-01-15', 'days': 30, 'soon': False, 'cost': 410, 'value': 450, 'risk': 410,
          'pnl': 40, 'pnl_pct': 9.7, 'reach': 0.4, 'side': 'down', 'since': '2026-12-01', 'pieces': [piece], 'events': [{'label': 'JOBS', 'date': '2027-01-08'}, {'label': 'EARN', 'date': '2027-01-12'}],
          'one': {'now': 197.4, 'now_kind': 'now', 'day_pct': 1.1, 'usual_day_pct': 2.0, 'break_even': 195.9, 'needs_pct': -0.8, 'max_gain': 590, 'max_loss': 410}}
    if rep:
        ln['report'] = rep
    scope = {'today': {'state': 'ok', 'usd': 5, 'pct': 0.2, 'ud': 0.3}, 'open': {'state': 'ok', 'usd': 40, 'pct': 9.7, 'lines': 1, 'priced': 1}, 'cash': {'usd': 1000, 'pct': 40},
             'spy1': {'state': 'ok', 'usd': 9}, 'top': {'state': 'ok', 'theme': 'AI', 'pct': 20}}
    out = {'state': 'ok', 'built_at': '2026-12-16T18:00:00+00:00', 'age_s': 1, 'accounts': [{'key': k, 'label': k} for k in ('ONE', 'TWO', 'THREE')],
           'scopes': {k: copy.deepcopy(scope) for k in ('ALL', 'ONE', 'TWO', 'THREE')}, 'lines': [ln]}
    if plan:
        out['scopes']['THREE']['plan'] = plan
    return out


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, p):
        return os.path.join(ROOT, p.split('?')[0].lstrip('/') or 'v2.html')


srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = 'http://127.0.0.1:%d/v2.html' % srv.server_address[1]
SERVED, ASKED, LOST = {}, [], []


def route(r):
    u = r.request.url.split('?')[0]
    if '/api/phone/' not in u:
        return r.fulfill(status=404, content_type='application/json', body='{}')
    n = u.rsplit('/', 1)[1]
    ASKED.append(n)
    if n in LOST:                                   # this one answer never comes
        return LOST.remove(n)
    d = SERVED['book'] if n == 'book' else SERVED['a']['home'] if n == 'home' else SERVED['a']['screens'][n]
    r.fulfill(status=200, content_type='application/json', body=json.dumps(d))


def open_page(b, a, bk=None, width=360, height=740):
    SERVED.update(a=a, book=bk or book())
    ctx = b.new_context(viewport={'width': width, 'height': height}, is_mobile=width < 800, has_touch=width < 800, device_scale_factor=2, timezone_id='America/Denver')
    ctx.clock.install(time=NOW)
    pg = ctx.new_page()
    pg.add_init_script(ns['WIDE'])
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)) if 'GridStack' not in str(e) and 'Chart' not in str(e) else None)
    pg.route('**/api/**', route)
    pg.goto(BASE, wait_until='domcontentloaded')
    pg.wait_for_selector('#r2 .r2-card')
    turn(pg, 14)
    return pg, ctx, errs


def turn(pg, n=4):
    for _ in range(n):
        pg.clock.run_for(100)
        pg.wait_for_timeout(60)


def stand(pg, n):
    pg.evaluate("(n) => { const t = document.querySelector('.r2-track'); t.scrollTo({left: n * t.clientWidth, behavior: 'instant'}); }", n)
    turn(pg, 5)


def text(pg, sel):
    return pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => n.innerText.replace(/\\s+/g, ' ').trim())", sel)


LV, NX = '#r2 [data-r2-n="6"]', '#r2 [data-r2-n="7"]'
SMALL = "(s) => [...document.querySelectorAll(s + ' *')].filter(n => [...n.childNodes].some(k => k.nodeType === 3 && k.textContent.trim()) && parseFloat(getComputedStyle(n).fontSize) < 11).map(n => n.textContent.slice(0, 20))"

with sync_playwright() as p:
    b = p.chromium.launch()
    for width in (360, 412):
        pg, ctx, errs = open_page(b, answers(), width=width)
        stand(pg, 6)
        t = text(pg, LV + ' .r2-lvl')
        check('LEVELS says range, volume and first hour (%d px)' % width, t[0] == 'range 86% volume 1.4\u00d7 first hour BROKE DOWN' and 'volume 0.6\u00d7' in t[1] and 'volume 1.0\u00d7' in t[2], t)
        cols = pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => getComputedStyle([...n.children].find(c => c.textContent.startsWith('volume')).querySelector('b')).color)", LV + ' .r2-lvl')
        check('far from a normal day is teal, near it is white (%d px)' % width, cols == [TEAL, TEAL, 'rgb(226, 232, 240)'], cols)
        check('nothing on LEVELS runs past its card or is under 11 px (%d px)' % width, not pg.evaluate(ns['PAST'], LV) and not pg.evaluate(SMALL, LV), (pg.evaluate(ns['PAST'], LV), pg.evaluate(SMALL, LV)))
        stand(pg, 7)
        check('nothing on NEXT runs past its card or is under 11 px (%d px)' % width, not pg.evaluate(ns['PAST'], NX) and not pg.evaluate(SMALL, NX), (pg.evaluate(ns['PAST'], NX), pg.evaluate(SMALL, NX)))
        check('no page error (%d px)' % width, not errs, errs)
        if width == 360:
            check('LEVELS fits one screen with the five days in it', pg.evaluate("(s) => { const e = document.querySelector(s); return e.scrollHeight - e.clientHeight; }", LV) <= 0)
            bars = pg.evaluate("(s) => [...document.querySelectorAll(s)].map(v => [...v.querySelectorAll('rect')].map(r => r.getAttribute('fill') + '@' + Math.round(r.getAttribute('x') / 16.4)))", LV + ' .r2-five svg')
            L, R, G = '#7CFF6B', '#ff5c33', '#5b6b88'
            check('five days: up, up, down, up; the first is grey', bars[0] == [G + '@0', L + '@1', L + '@2', R + '@3', L + '@4'], bars[0])
            check('a missing day keeps its place empty, and the day after it is grey; a day inside the one before is grey', bars[1] == [G + '@0', R + '@1', G + '@3', G + '@4'], bars[1])
            check('two equal days are grey', bars[2][2].startswith(G), bars[2])
            rows = text(pg, NX + ' .r2-list:last-of-type .r2-drow')
            check('REPORTS: six at most, by date, before or after the bell, a dash where nothing is priced',
                  rows == ['THU 17 AAAAA before \u00b112.4%', 'THU 17 BBB after \u00b13.0%', 'FRI 18 CCC \u2014', 'MON 21 DDD after \u00b12.0%', 'TUE 22 BRK.B before \u00b12.0%', 'WED 23 FFF before \u00b15.0%'], rows)
            cols = pg.evaluate("(s) => [...document.querySelectorAll(s)].map(n => getComputedStyle(n).color === '%s')" % TEAL, NX + ' .r2-rv')
            check('teal where the options charge far more or far less than the usual move', cols == [True, False, False, False, True, False], cols)
            pg.click('#r2 .r2-q')
            turn(pg, 2)
            key = ' '.join(text(pg, '#r2 .r2-keybox .r2-ktext'))
            check('the ? sheet explains REPORTS', 'REPORTS. The six largest' in key and not pg.evaluate(SMALL, '#r2 .r2-keybox'), key)
            pg.click('#r2 [data-r2-close]')
            stand(pg, 6)
            pg.click('#r2 .r2-q')
            turn(pg, 2)
            key = ' '.join(text(pg, '#r2 .r2-keybox .r2-ktext'))
            check('the ? sheet explains RANGE, VOLUME and the five days', all(x in key for x in ('RANGE. Today', 'VOLUME. Today', 'VALUE, LAST FIVE DAYS.')) and 'RANGE USED' not in key, key)
        ctx.close()

    # what is missing stays away, and nothing is invented for it
    a = answers()
    del a['screens']['next']['reports']
    for r in a['screens']['levels']['rows']:
        r.pop('value_days'), r.pop('volume_x')
    pg, ctx, errs = open_page(b, a)
    stand(pg, 7)
    check('no large company reports: no card', 'REPORTS' not in ' '.join(text(pg, NX)), text(pg, NX))
    pg.click('#r2 .r2-q')
    turn(pg, 2)
    check('and its line leaves the ? sheet', 'REPORTS.' not in ' '.join(text(pg, '#r2 .r2-keybox')))
    pg.click('#r2 [data-r2-close]')
    stand(pg, 6)
    check('without its bars LEVELS has no volume and no five days', 'volume' not in ' '.join(text(pg, LV)) and 'FIVE DAYS' not in ' '.join(text(pg, LV)) and len(text(pg, LV + ' .r2-lv')) == 3)
    pg.click('#r2 .r2-q')
    turn(pg, 2)
    key = ' '.join(text(pg, '#r2 .r2-keybox .r2-ktext'))
    check('and the ? sheet does not explain what is not there', 'RANGE. Today' in key and 'VOLUME.' not in key and 'FIVE DAYS' not in key, key)
    check('no page error when they are missing', not errs, errs)
    ctx.close()

    # as it goes live: the hub sends the five days and no volume (Yahoo's 5-minute bars hold shares that never traded)
    a = answers()
    for r in a['screens']['levels']['rows']:
        r.pop('volume_x')
    pg, ctx, errs = open_page(b, a)
    stand(pg, 6)
    t = text(pg, LV + ' .r2-lvl')
    check('without a volume the line keeps range and first hour', t[0] == 'range 86% first hour BROKE DOWN' and 'VALUE, LAST FIVE DAYS' in ' '.join(text(pg, LV)), t)
    pg.click('#r2 .r2-q')
    turn(pg, 2)
    key = ' '.join(text(pg, '#r2 .r2-keybox .r2-ktext'))
    check('and the ? sheet explains the five days, not the volume', 'VALUE, LAST FIVE DAYS.' in key and 'VOLUME.' not in key and not errs, (key, errs))
    ctx.close()

    # an answer that never comes is asked for again after a minute (BUILD's find, report 20261225-0838Z)
    ASKED.clear()
    LOST.append('next')
    pg, ctx, errs = open_page(b, answers())
    stand(pg, 7)
    before = ASKED.count('next')
    empty = 'WHAT EACH DAY COSTS' not in ' '.join(text(pg, NX))
    for _ in range(14):
        pg.clock.run_for(5000)
        pg.wait_for_timeout(40)
    turn(pg, 3)
    check('a screen whose answer is lost is asked for again within the next minute or so', before == 1 and empty and ASKED.count('next') >= 2 and 'WHAT EACH DAY COSTS' in ' '.join(text(pg, NX)),
          (before, empty, ASKED.count('next'), text(pg, NX)))
    check('and the others are asked once a minute, not more', max(ASKED.count(n) for n in ('flow', 'rates', 'vol')) <= 3, ASKED)
    ctx.close()

    # late: grey, the new figures as well
    a = answers()
    for r in a['screens']['levels']['rows']:
        r['state'] = 'stale'
    pg, ctx, errs = open_page(b, a)
    stand(pg, 6)
    loud = pg.evaluate("(s) => [...document.querySelectorAll(s + ' b,' + s + ' .r2-lb span')].map(n => getComputedStyle(n).color).filter(c => c === '%s' || c === '%s' || c === '%s')" % (TEAL, LIME, RED), LV + ' .r2-lv')
    check('late LEVELS are grey, volume and price as well', not loud, loud)
    ctx.close()

    # BOOK: the plan in its own account only
    pg, ctx, errs = open_page(b, answers(), book(rep={'priced_pct': 6.1, 'usual_pct': 4.2, 'date': '2027-01-12'}))
    pg.click('#r2 [data-r2-book]')
    turn(pg, 6)
    pg.wait_for_selector('.r2b-row')
    seen = []
    for i in range(4):
        pg.evaluate("(i) => document.querySelectorAll('.r2b-tabs button')[i].click()", i)
        turn(pg, 2)
        seen.append(len(text(pg, '.r2b-plan')))
    check('PLAN stands in its own account and in no other', seen == [0, 0, 0, 1], seen)
    t = text(pg, '.r2b-plan')[0]
    check('the levels with their distance, the dated buys, and SPY now', all(x in t for x in ('PLAN', 'SPY 612.40', '+14% 700', '\u22125% 580', '\u221228% 440', 'DEC 11 1/8', 'DEC 18 1/4', 'FEB 10 half left')), t)
    cols = pg.evaluate("() => [...document.querySelectorAll('.r2b-plan .r2b-ruler b')].map(n => n.textContent + ' ' + getComputedStyle(n).color)")
    check('done is lime, the next one teal', any(x.startswith('+14%') and LIME in x for x in cols) and any(x.startswith('\u22125%') and TEAL in x for x in cols), cols)
    check('nothing in it runs past the card', not pg.evaluate("""() => { const c = document.querySelector('.r2b-plan'), k = c.getBoundingClientRect(); return [...c.querySelectorAll('.m, .r2b-small')].filter(n => { const r = n.getBoundingClientRect(); return r.right > k.right - 2 || r.left < k.left + 2; }).map(n => n.textContent); }"""))
    pg.click('.r2b-row')
    turn(pg, 2)
    check('one position says what its report is priced at', 'report \u00b16.1% usual 4.2%' in text(pg, '.r2b-tl .r2-hd')[0], text(pg, '.r2b-tl'))
    pg.click('#r2 .r2-q')
    turn(pg, 2)
    check('BOOK\'s ? sheet explains the report and the plan', all(x in ' '.join(text(pg, '#r2 .r2-keybox')) for x in ('Report: the move its options charge for', 'PLAN: how far SPY is')))
    check('no page error in BOOK', not errs, errs)
    ctx.close()

    # the plan without a price, close to a level, and empty
    for name, plan, want, wont in (
            ('without a price of SPY the levels stay, without a distance', dict(PLAN, now=None, state='no_reading'), ('no reading', '700', '580'), ('%', 'NOW')),
            ('two that would touch: the next level is written, NOW is not', dict(PLAN, now=585.0, levels=[{'price': 580, 'done': False}, {'price': 440, 'done': False}]), ('\u22120.9% 580',), ('NOW',)),
            ('dates alone', dict(PLAN, levels=[]), ('DEC 18 1/4',), ('NOW',)),
            ('levels alone', dict(PLAN, buys=[]), ('\u22125% 580',), ('DEC 18',))):
        pg, ctx, errs = open_page(b, answers(), book(plan))
        pg.click('#r2 [data-r2-book]')
        turn(pg, 6)
        pg.evaluate("() => document.querySelectorAll('.r2b-tabs button')[3].click()")
        turn(pg, 2)
        t = ' '.join(text(pg, '.r2b-plan'))
        check('PLAN, ' + name, all(x in t for x in want) and not any(x in t for x in wont) and not errs, (t, errs))
        ctx.close()

    # the wide page shows the same cards
    pg, ctx, errs = open_page(b, answers(), width=1920, height=1080)
    pg.wait_for_selector('.r2w-cols .r2b-row')
    cal, lv = text(pg, '[data-w="calendar"]')[0], text(pg, '[data-w="levels"]')[0]
    check('the wide page: REPORTS stands under the calendar, volume and the five days under LEVELS', 'REPORTS' in cal and 'AAAAA' in cal and 'volume 1.4\u00d7' in lv and 'VALUE, LAST FIVE DAYS' in lv, (cal[:200], lv[:200]))
    past = pg.evaluate("""() => [...document.querySelectorAll('.r2w-cols .r2-card')].flatMap(c => { const k = c.getBoundingClientRect(); return [...c.querySelectorAll('span,b')].filter(n => { const r = n.getBoundingClientRect(); return r.width && r.right > k.right + 1; }).map(n => n.textContent.slice(0, 20)); })""")
    check('the wide page: nothing runs past its card', not past, past)
    pg.evaluate("() => document.querySelectorAll('.r2b-tabs button')[3].click()")
    turn(pg, 2)
    check('the wide page: PLAN in its account', len(text(pg, '[data-w="book"] .r2b-plan')) == 1)
    check('no page error on the wide page', not errs, errs)
    ctx.close()
    b.close()

print('ALL PASS' if not fails else 'FAILED: %d' % len(fails))
sys.exit(1 if fails else 0)

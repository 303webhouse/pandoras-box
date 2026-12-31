/* Phone, the look at /app (R-IV.1638, build 33; the default since R-IV.1641(b)). The loader in v2.html
 * loads this file and phone-r2.css at 768 px or narrower; ?phone=old loads phone-v2, the look before it.
 *
 * Home draws only from GET /api/phone/home. Each of the seven swipe screens reads ONE route,
 * GET /api/phone/screen/<name>: once right after Home, and again when it is swiped to. The fields read are listed in the
 * lane's contract (C:\lane-state\phone-r2\CONTRACT.md). A card whose data is absent is left
 * out; nothing says "coming soon" (R-IV.1638(h)).
 *
 * R-IV.1638(d)1: no sentence outside the ? key. The key's lines (KEY below) are the only
 * sentences this file draws; every other word is a label from the drawings, a ticker, a date,
 * a report name or a state word of (e). Words served by the hub are drawn only when they are
 * in one of the closed word sets below; reasons and basis lines are never drawn.
 * (d)3: yields, the dollar, oil, gold, bitcoin and VIX are white or teal, never lime or
 * vermilion (VIX's small word "stress" is the one exception).
 * (d)5: times are Mountain and say MT.
 * No list here shows which names are held, and no book figure is read or drawn.
 * BOOK opens the page's own Positions panel (#positions), as phone-v2 does.
 */
(function () {
  'use strict';

  var NARROW = window.matchMedia('(max-width: 768px)');

  var LIME = '#7CFF6B', RED = '#ff5c33', TEAL = '#14b8a6', AMBER = '#f5a524', WHITE = '#e2e8f0';
  var GREY = '#8b98ad', DIM = '#7f90aa', CARD = '#0b1122', LINE = '#1b2745', TRACK = '#22314F';
  var TRACK2 = '#1b2947', NAVY = '#33466e';

  var SCREENS = ['home', 'futures', 'flow', 'sectors', 'rates', 'vol', 'levels', 'next'];
  var PILLS = ['', 'MARKETS', 'FLOW', 'SECTORS', 'RATES', 'VOL', 'LEVELS', 'NEXT'];
  var GO = { home: 0, futures: 1, flow: 2, sectors: 3, rates: 4, vol: 5, levels: 6, next: 7 };

  /* ── The ? key: the only sentences on the phone (KEY-WORDS.txt, Key.html) ───────────────── */
  var KEY = {
    home: { title: 'HOW TO READ HOME', rows: [
      { pic: 'dial', text: 'BIAS. 0 is most bearish, 100 most bullish' },
      { pic: 'ribbon', text: 'REGIME. The last 40 trading days' },
      { pic: 'crowd', text: 'CROWD. Dot is options traders, ring is futures traders. Far right: all bullish' },
      { pic: 'premium', text: 'PREMIUM. What SPY options price in, then how much SPY has really moved' },
      { pic: 'squares', text: 'Above or below the 20, 50 and 200-day average. Hollow: crossed today' },
      { pic: 'usual', text: 'Today\u2019s move. The ticks mark a normal day' },
      { pic: 'flow', text: 'FLOW. Money into calls minus money into puts' },
      { pic: 'breadth', text: 'BREADTH. Share of stocks above those three averages' }
    ] },
    futures: { title: 'HOW TO READ MARKETS', rows: [
      { pic: 'night', text: 'Navy bar: the last session\u2019s regular-hours range. Teal: the range since the close. Thin line: the last close. Dot: now.', card: 'indexes' },
      { pic: 'spark', text: 'A fund stands in for each market. Go by its percent; the price is the fund\u2019s own.' }
    ] },
    flow: { title: 'HOW TO READ FLOW', rows: [
      { pic: 'tide', text: 'TIDE. Money going into calls and into puts across the whole market. The number is calls minus puts.', card: 'tide' },
      { pic: 'movers', text: 'WHO MOVES THE TIDE. The stocks pulling it up and down the most.', card: 'movers' },
      { pic: 'prints', text: 'BIG PRINTS. Yesterday\u2019s largest one-way option bets, one contract a row. OPENED: still there this morning. CLOSED: someone getting out.', card: 'prints' }
    ] },
    sectors: { title: 'HOW TO READ SECTORS', rows: [
      { pic: 'cells', text: 'Colour is today\u2019s move. White outline: SPY. Dot: ahead of or behind SPY over 20 days.', card: 'today' },
      { pic: 'leads', text: 'WHO LEADS, over 20 days. Equal: the average stock against the giants. Small: small companies against large. Spenders: shops and cars against groceries. Chips: chipmakers against SPY. Copper: copper against gold.', card: 'leads' },
      { pic: 'breadth', text: 'ABOVE THEIR AVERAGE. The share of your watchlist\u2019s names above each average.', card: 'above' }
    ] },
    rates: { title: 'HOW TO READ RATES', rows: [
      { pic: 'curve', text: 'Solid line: today. Dashed: a month ago. bp: hundredths of a percent.', card: 'curve' },
      { pic: 'usual', text: '2s10s: the 10-year yield minus the 2-year. CREDIT: the extra yield junk bonds pay. REAL: the 10-year after inflation. BREAKEVEN: the inflation the bond market expects.' }
    ] },
    vol: { title: 'HOW TO READ VOL', rows: [
      { pic: 'priced', text: 'PREMIUM. Dot: what options price in. Ring: how much it has really moved in 20 days. Dot left of the ring means options are cheap, calls and puts alike.', card: 'premium' },
      { pic: 'vixcurve', text: 'VIX CURVE. The price of fear for the next 9 days out to 6 months. Rising is calm. Falling is stress.', card: 'curve' },
      { pic: 'flow', text: 'PUT MARKUP. How much more puts cost than calls. EXIT COST. The spread you pay to get out, against normal.', card: 'put_markup|exit_cost' },
      { pic: 'movers', text: 'CHEAPEST AND DEAREST. What options price in, as a share of how much the stock has moved. E: reports earnings within two weeks.', card: 'cheap_dear' }
    ] },
    levels: { title: 'HOW TO READ LEVELS', rows: [
      { pic: 'map', text: 'Navy: the last session\u2019s range. Teal: value, where most of its trading was done. Line in the teal: the busiest price. Bracket: overnight. Dot: now.' },
      { pic: 'used', text: 'RANGE. Today\u2019s range as a share of a normal day. It does not say which way comes next.' },
      { pic: 'busy', text: 'VOLUME. Today\u2019s trading against a normal day up to this hour. 1.0\u00d7 is normal.', card: 'volume' },
      { pic: 'hour', text: 'FIRST HOUR. Whether price has left the range of the first hour.' },
      { pic: 'five', text: 'VALUE, LAST FIVE DAYS. Where each day\u2019s trade settled. Green: higher than the day before. Red: lower. Dot: now.', card: 'five' }
    ] },
    next: { title: 'HOW TO READ NEXT', rows: [
      { pic: 'days', text: 'Each bar is the size of move SPY options price in for that day, up or down. About two days in three stay inside it.', card: 'days' },
      { pic: 'report', text: 'REPORTS. The six largest companies next up. Band: the move their options charge for. Ticks: the usual move after the last four reports.', card: 'reports' }
    ] }
  };
  var COLOURS = [[LIME, 'up, bullish'], [RED, 'down, bearish'], [TEAL, 'notable, no side'], [AMBER, 'late or missing']];

  /* ── Small helpers ─────────────────────────────────────────────────────────────────────── */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  /* Naive timestamps from this backend are UTC (v2.js isoUtc). */
  function isoUtc(s) {
    if (!s) return null;
    s = String(s);
    if (/^\d{4}-\d\d-\d\d$/.test(s)) return null;           // a date is not an instant
    return /[zZ]$|[+-]\d\d:?\d\d$/.test(s) ? s : s + 'Z';
  }
  function ms(iso) { var t = Date.parse(isoUtc(iso) || ''); return Number.isFinite(t) ? t : null; }
  function num(v) { var n = v == null || v === '' ? NaN : Number(v); return Number.isFinite(n) ? n : null; }
  function has(o) { return o != null && typeof o === 'object'; }
  function okish(o) { return has(o) && (o.state === 'ok' || o.state === 'closed' || o.state == null); }
  var MINUS = '\u2212';
  /* A zero (as rounded) carries no sign: "0.00%", "0.0". dp < 0 is read as 0 places. */
  function signed(v, dp) {
    var t = Math.abs(v).toFixed(Math.max(0, dp));
    return (Number(t) === 0 ? '' : v > 0 ? '+' : MINUS) + t;
  }
  function signedPct(v, dp) { return signed(v, dp) + '%'; }
  function smallPct(v) { return signedPct(v, Math.abs(v) < 0.1 ? 2 : 1); }
  function price(v) {
    if (v == null) return '\u2014';
    return Math.abs(v) >= 1000 ? Math.round(v).toLocaleString('en-US') : v.toFixed(2);
  }
  function price2(v) {      // MARKETS keeps two places up to 10,000
    if (v == null) return '\u2014';
    var dp = Math.abs(v) >= 10000 ? 0 : 2;
    return v.toLocaleString('en-US', { minimumFractionDigits: dp, maximumFractionDigits: dp });
  }
  function money(v, withSign) {
    var a = Math.abs(v), s = withSign ? (v >= 0 ? '+' : MINUS) : '';
    if (a >= 1e9) return s + '$' + (a / 1e9).toFixed(1) + 'B';
    if (a >= 1e6) return s + '$' + (a >= 1e8 ? Math.round(a / 1e6) : (a / 1e6).toFixed(a >= 1e7 ? 0 : 1)) + 'M';
    return s + '$' + Math.round(a / 1e3) + 'K';
  }
  function clamp(x, lo, hi) { return Math.max(lo, Math.min(hi, x)); }
  function alpha(hex, a) { return hex + a; }

  var MT_HM = new Intl.DateTimeFormat('en-US', { timeZone: 'America/Denver', hour: 'numeric', minute: '2-digit' });
  var ET_WD = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short' });
  var ET_YMD = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' });
  /* "1:42 PM MT", "11 AM MT" (R-IV.1638(d)5). */
  function mt(iso) {
    var t = ms(iso);
    if (t == null) return '';
    return MT_HM.format(new Date(t)).replace(':00 ', ' ') + ' MT';
  }
  /* R-IV.1649(c)2: which copy this is and when it was loaded, for the foot of the ? sheet. The page's
     own check (v2.html) reloads an old copy by itself, so there is no button beside it. */
  var PIN = /\?v=(\d+)/.exec((document.currentScript || {}).src || ''), LOADED = new Date(window.pv2LoadedAt || Date.now());
  function versionLine() { return (PIN ? 'v' + PIN[1] + ', ' : '') + 'loaded ' + MT_WD.format(LOADED) + ' ' + MT_HM.format(LOADED); }
  var MT_YMD = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Denver', year: 'numeric', month: '2-digit', day: '2-digit' });
  var MT_WD = new Intl.DateTimeFormat('en-US', { timeZone: 'America/Denver', weekday: 'short' });
  /* R-IV.1647(c)14: a late time from another day (his day, in Mountain) says that day, "TUE", because
     "2 PM MT" would read as today's. A date without an hour can only say its day. */
  function lateTime(v) {
    var t = ms(v);
    if (t == null) return /^\d{4}-\d\d-\d\d$/.test(String(v || '')) ? wd(v) : '';
    return MT_YMD.format(new Date(t)) === MT_YMD.format(new Date()) ? mt(v) : MT_WD.format(new Date(t)).toUpperCase();
  }
  function dayNoon(d) { return new Date(String(d).slice(0, 10) + 'T17:00:00Z'); }
  function wd(d) { return d ? ET_WD.format(dayNoon(d)).toUpperCase() : ''; }
  function dayNum(d) { return d ? String(Number(String(d).slice(8, 10))) : ''; }
  function etDate(t) { return ET_YMD.format(new Date(t)); }
  /* The weekday before d, skipping the weekend (holidays are not known here). */
  function prevWeekday(d) {
    var t = Date.parse(d + 'T12:00:00Z') - 86400000;
    while ([0, 6].indexOf(new Date(t).getUTCDay()) >= 0) t -= 86400000;
    return new Date(t).toISOString().slice(0, 10);
  }

  /* Lean -> colour (lime bullish, vermilion bearish, teal notable, white neutral). */
  function leanHex(lean) {
    var l = String(lean || '').toLowerCase();
    if (l.indexOf('bull') >= 0) return LIME;
    if (l.indexOf('bear') >= 0) return RED;
    if (l === 'notable') return TEAL;
    return WHITE;
  }
  var RS_LIME = ['uptrend', 'melt_up', 'recovery', 'narrow_uptrend'];
  var RS_RED = ['breakdown', 'bear_market', 'bear_market_rally', 'crash_liquidation'];

  /* R-IV.1646(b)4 and 5. LATE is grey all through: the number, the bar, the border and the picture.
     CLOSED is asleep: dimmed, with CLOSE. Every drawing below asks these two, never its own rule. */
  var SLATE = '#5b6b88', DUSK = '#33415f';
  function late(o) { return has(o) && o.state === 'stale'; }
  function shut(o) { return has(o) && o.state === 'closed'; }
  function tone(o, colour) { return late(o) ? GREY : colour; }
  function asleep(o) { return shut(o) ? ' r2-asleep' : ''; }
  var CLOSE = '<span style="color:' + DIM + '">CLOSE</span>';

  /* ── Drawing pieces ────────────────────────────────────────────────────────────────────── */
  function hd(label, right, rightStyle) {
    return '<span class="r2-hd"><span class="r2-lb">' + label + '</span><span class="r2-hr"'
      + (rightStyle ? ' style="' + rightStyle + '"' : '') + '>' + (right || '') + '</span></span>';
  }
  function abs(style) { return '<span style="position:absolute;' + style + '"></span>'; }

  /* R-IV.1638(d)4: today's move in usual days. Centre unchanged, ticks one usual day, ends 2.5. */
  function usualBar(ud, colour) {
    if (ud == null) return '';
    var w = clamp(Math.abs(ud), 0, 2.5) * 20;
    var left = ud >= 0 ? 50 : 50 - w;
    return '<span class="r2-ubar" role="img" aria-label="' + Math.abs(ud).toFixed(1) + ' usual days">'
      + abs('left:0;right:0;top:2px;height:4px;border-radius:2px;background:' + TRACK2)
      + abs('left:' + left.toFixed(1) + '%;width:' + Math.max(w, 1.5).toFixed(1) + '%;top:2px;height:4px;border-radius:2px;background:' + colour)
      + abs('left:30%;top:0;width:1px;height:8px;background:' + DIM)
      + abs('left:70%;top:0;width:1px;height:8px;background:' + DIM)
      + '</span>';
  }
  /* A bar from a centre zero: frac in -1..1 of the half width. */
  function centreBar(frac, colour) {
    var w = clamp(Math.abs(frac), 0, 1) * 50;
    return '<span class="r2-cbar">'
      + abs('left:0;right:0;top:4px;height:6px;border-radius:3px;background:' + TRACK)
      + abs('left:' + (frac >= 0 ? 50 : 50 - w).toFixed(1) + '%;width:' + w.toFixed(1) + '%;top:4px;height:6px;border-radius:3px;background:' + colour)
      + abs('left:50%;top:1px;width:1px;height:12px;background:' + GREY)
      + '</span>';
  }
  function fillBar(pct, colour, tickAt) {
    return '<span class="r2-cbar">'
      + abs('left:0;right:0;top:4px;height:6px;border-radius:3px;background:' + TRACK)
      + abs('left:0;width:' + clamp(pct, 0, 100).toFixed(1) + '%;top:4px;height:6px;border-radius:3px;background:' + colour)
      + (tickAt != null ? abs('left:' + tickAt.toFixed(1) + '%;top:1px;width:1px;height:12px;background:' + GREY) : '')
      + '</span>';
  }
  function dial(pos, grey) {
    var seg = (grey ? [DUSK, DUSK, DUSK, DUSK, DUSK] : [RED, '#a8452f', DUSK, '#4f9a4b', LIME]).map(function (c) {
      return '<span style="flex:1;height:6px;border-radius:2px;background:' + c + '"></span>';
    }).join('');
    return '<span class="r2-dial" role="img" aria-label="' + pos + ' of 100">' + seg
      + (pos != null ? abs('left:calc(' + pos + '% - 2px);top:0;width:4px;height:14px;border-radius:2px;background:' + (grey ? GREY : WHITE) + ';box-shadow:0 0 0 2px ' + CARD) : '')
      + '</span>';
  }
  function ribbon(labels, held, grey) {
    var list = (labels || []).slice(-40);
    var strong = clamp(num(held) || 0, 0, list.length);
    return '<span class="r2-ribbon" role="img" aria-label="40 sessions">' + list.map(function (lb, i) {
      var c = grey ? SLATE : RS_RED.indexOf(lb) >= 0 ? RED : RS_LIME.indexOf(lb) >= 0 ? LIME : SLATE;
      return '<span style="background:' + c + ';opacity:' + (i >= list.length - strong ? 1 : 0.72) + '"></span>';
    }).join('') + '</span>';
  }
  function crowdBar(dot, ring, grey) {
    var c = grey ? GREY : TEAL;
    return '<span class="r2-cbar">'
      + abs('left:0;right:0;top:4px;height:6px;border-radius:3px;background:linear-gradient(90deg,' + c + '99 0%,' + c + '99 10%,' + TRACK + ' 10%,' + TRACK + ' 90%,' + c + '99 90%,' + c + '99 100%)')
      + abs('left:50%;top:2px;width:1px;height:10px;background:' + DIM)
      + (dot != null ? abs('left:calc(' + dot + '% - 5px);top:2px;width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:' + c + ';border:2px solid ' + c) : '')
      + (ring != null ? abs('left:calc(' + ring + '% - 5px);top:2px;width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:' + CARD + ';border:2px solid ' + GREY) : '')
      + '</span>';
  }
  function premiumBar(pos, colour) {
    if (pos == null) return '<span class="r2-cbar">' + abs('left:0;right:0;top:4px;height:6px;border-radius:3px;background:' + TRACK) + '</span>';
    var lo = Math.min(pos, 50), hi = Math.max(pos, 50);
    return '<span class="r2-cbar">'
      + abs('left:0;right:0;top:4px;height:6px;border-radius:3px;background:' + TRACK)
      + abs('left:' + lo + '%;width:' + (hi - lo) + '%;top:4px;height:6px;border-radius:3px;background:' + colour)
      + abs('left:50%;top:1px;width:1px;height:12px;background:' + GREY)
      + '</span>';
  }
  function squares(row) {
    if (!has(row)) return '';
    return '<span class="r2-sq" role="img" aria-label="20 50 200">' + ['20', '50', '200'].map(function (n) {
      var s = row[n];
      if (!has(s)) return '<i style="border-color:' + LINE + '"></i>';
      var c = s.above ? LIME : RED;
      return '<i style="border-color:' + c + ';background:' + (s.changed ? 'transparent' : c) + '"></i>';
    }).join('') + '</span>';
  }
  /* R-IV.1673(a): ONE row of buttons and one row of dots for all the screens, and neither is part of a screen.
     A swipe moves the data; the row stays where it is and its light runs to the next button with the finger.
     The light is a second copy of the row, dark letters on teal, of which only one button's width shows. */
  function pillsHtml() {
    var names = PILLS.slice(1);
    return '<div class="r2-pills">' + names.map(function (t, i) {
      return '<button type="button" class="r2-pill m" data-r2-go="' + (i + 1) + '">' + t + '</button>';
    }).join('') + '<span class="r2-lit" aria-hidden="true">' + names.map(function (t) { return '<span class="r2-pill m">' + t + '</span>'; }).join('') + '</span></div>';
  }
  /* A range map: yesterday's range (navy), value (teal), the busiest price, the last close,
     the overnight bracket and now (white dot). Prices -> 3.7%..96.3% of the width. */
  function rangeMap(r) {
    var keys = ['y_low', 'y_high', 'val', 'vah', 'poc', 'close', 'now', 'on_low', 'on_high'];
    var vals = keys.map(function (k) { return num(r[k]); }).filter(function (v) { return v != null; });
    if (vals.length < 2) return '';
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    if (hi <= lo) hi = lo + 1;
    var x = function (v) { return 3.7 + (v - lo) / (hi - lo) * 92.6; };
    var out = '<span class="r2-map" role="img" aria-label="map">';
    var yl = num(r.y_low), yh = num(r.y_high), vl = num(r.val), vh = num(r.vah), poc = num(r.poc);
    var cl = num(r.close), now = num(r.now), ol = num(r.on_low), oh = num(r.on_high);
    if (yl != null && yh != null) out += abs('left:' + x(yl).toFixed(1) + '%;width:' + (x(yh) - x(yl)).toFixed(1) + '%;top:8px;height:3px;border-radius:2px;background:' + NAVY);
    /* R-IV.1641(c)4: value read 30+ minutes before its session's close (a half day) is amber. */
    var vcol = late(r) ? GREY : r.value_late ? AMBER : TEAL;
    if (vl != null && vh != null) out += abs('left:' + x(vl).toFixed(1) + '%;width:' + (x(vh) - x(vl)).toFixed(1) + '%;top:3px;height:13px;border-radius:3px;background:' + vcol + '4d');
    if (poc != null) out += abs('left:' + x(poc).toFixed(1) + '%;top:3px;width:2px;height:13px;background:' + vcol);
    if (cl != null) out += abs('left:' + x(cl).toFixed(1) + '%;top:1px;width:1px;height:17px;background:' + GREY);
    if (now != null) out += abs('left:calc(' + x(now).toFixed(1) + '% - 6px);top:3px;width:12px;height:12px;box-sizing:border-box;border-radius:50%;background:' + tone(r, WHITE) + ';border:2px solid ' + CARD);
    if (ol != null && oh != null) out += abs('left:' + x(ol).toFixed(1) + '%;width:' + (x(oh) - x(ol)).toFixed(1) + '%;top:21px;height:4px;box-sizing:border-box;border:1px solid ' + GREY + ';border-top:0');
    return out + '</span>';
  }
  /* R-IV.1637(b)4: with no stored value area the word is against yesterday's range instead. */
  var VALUE_WORDS = { 'GAP UP': LIME, 'ABOVE VALUE': LIME, 'IN VALUE': WHITE, 'BELOW VALUE': RED, 'GAP DOWN': RED,
    'ABOVE YESTERDAY': LIME, 'INSIDE YESTERDAY': WHITE, 'BELOW YESTERDAY': RED };
  function poly(vals, w, h, pad) {
    var v = vals.map(num).filter(function (x) { return x != null; });
    if (v.length < 2) return '';
    var lo = Math.min.apply(null, v), hi = Math.max.apply(null, v), rng = hi - lo || 1, step = w / (v.length - 1);
    return v.map(function (y, i) { return (i * step).toFixed(1) + ',' + (pad + (h - 2 * pad) * (1 - (y - lo) / rng)).toFixed(1); }).join(' ');
  }
  /* VIX over 3-month VIX: calm under 0.92, flat to 1.00, stress at 1.00 and above ((f)2). */
  function curveWord(ratio) {
    var r = num(ratio);
    if (r == null) return null;
    return r >= 1 ? 'stress' : r >= 0.92 ? 'flat' : 'calm';
  }
  function curveWordHtml(w) {
    return w ? '<span style="color:' + (w === 'stress' ? RED : GREY) + '">' + w + '</span>' : '';
  }
  var MISSING = '<span style="color:' + AMBER + '">no reading</span>';

  /* ── Home ───────────────────────────────────────────────────────────────────────────────── */
  var TILE_KEYS = { 'S&P': 'spx', 'Nasdaq': 'ndx', 'Russell': 'rut', 'VIX': 'vix', '10-year yield': 'tnx',
    'Dollar index': 'dxy', 'Crude': 'oil', 'Gold': 'gold', 'Bitcoin': 'btc', 'Credit': 'credit' };
  var ETF_OF = { spx: 'SPY', ndx: 'QQQ', rut: 'IWM' };
  var LABEL = { vix: 'VIX', tnx: '10-YEAR', dxy: 'DOLLAR', oil: 'OIL', gold: 'GOLD', btc: 'BITCOIN', credit: 'CREDIT' };
  var TILE_GO = { vix: 'vol', tnx: 'rates', credit: 'rates', dxy: 'rates', oil: 'futures', gold: 'futures', btc: 'futures' };

  function tileMap(home) {
    var by = {};
    (home.tiles || []).forEach(function (t) {
      if (!has(t)) return;
      var k = t.key || TILE_KEYS[t.name];
      if (k && !by[k]) by[k] = t;
    });
    return by;
  }
  function inSession(home) { return home.session === 'regular'; }

  function tileHtml(k, t, home, alarmOn) {
    var regular = inSession(home);
    var isIndex = !!ETF_OF[k];
    var label = isIndex ? ETF_OF[k] : LABEL[k];
    var go = isIndex ? (regular ? 'levels' : 'futures') : TILE_GO[k];
    var right = isIndex ? squares(((home.trend || {}).rows || {})[ETF_OF[k]]) : '';
    var ud = has(t) ? num(t.ud) : null;
    var big = '\u2014', bigColour = WHITE, small = '', bar = '', dim = false, style = '';
    var stock = isIndex || k === 'credit';
    if (!has(t) || t.state === 'no_reading') {
      small = MISSING;
    } else {
      var pct = num(t.pct), last = num(t.last);
      var moveColour = WHITE;
      if (stock) {
        var mag = ud != null ? Math.abs(ud) : (pct != null ? Math.abs(pct) : 0);   // no ud: a usual day read as 1%
        var dir = ud != null ? ud : pct;
        if (mag >= 0.25 && dir) moveColour = dir > 0 ? LIME : RED;
        if (ud != null && Math.abs(ud) >= 2) style = 'background:' + alpha(moveColour, '33') + ';border-color:' + moveColour;
      } else if (ud != null && Math.abs(ud) >= 2) {
        moveColour = TEAL;                    // macro tiles turn teal from 2 usual days
      }
      if (isIndex) {
        big = pct == null ? '\u2014' : signedPct(pct, 2);
        small = price(last);
      } else if (k === 'credit') {
        big = pct == null ? '\u2014' : signedPct(pct, 1);
        small = num(t.spread_bp) != null ? Math.round(num(t.spread_bp)) + ' bp' : '';
      } else if (k === 'vix') {
        big = last == null ? '\u2014' : last.toFixed(1);
        var cw = curveWord(t.curve_ratio);
        var chg = num(t.change_pts);
        if (!regular && !t.live) {              // R-IV.1678: the index has its own bars from 3:15 ET
          dim = true;
          right = CLOSE;
          small = curveWordHtml(cw);
        } else if (alarmOn && pct != null) {
          small = signedPct(pct, 0);
        } else {
          small = (chg != null ? signed(chg, 1) + ' ' : '') + curveWordHtml(cw);
        }
      } else if (k === 'tnx') {
        big = last == null ? '\u2014' : (t.approx ? '\u2248' : '') + last.toFixed(2) + '%';
        small = bpStr(num(t.change_bp));
      } else if (k === 'oil' || k === 'gold') {
        /* R-IV.1690: a fund stands in, and its price is not a barrel's or an ounce's: the percent is the
           reading, and the small line says whose price it is. */
        big = pct == null ? '\u2014' : signedPct(pct, 2);
        small = esc(t.symbol || '') + ' ' + price(last);
      } else {
        big = price(last);
        small = pct != null ? smallPct(pct) : '';
      }
      bigColour = moveColour;
      bar = usualBar(ud, stock ? (moveColour === WHITE ? GREY : moveColour) : (moveColour === TEAL ? TEAL : GREY));
      if (late(t)) {
        bigColour = GREY; style = '';
        bar = usualBar(ud, GREY);
        small = '<span style="color:' + AMBER + '">' + esc(lateTime(t.as_of)) + '</span>';
      } else if (shut(t)) {
        dim = true; style = '';
        if (isIndex) small = CLOSE; else right = CLOSE;
      }
    }
    return '<button type="button" class="r2-tile' + (dim ? ' r2-asleep' : '') + '" data-r2-go="' + GO[go] + '"'
      + (style ? ' style="' + style + '"' : '') + '>'
      + '<span class="r2-tl">' + label + right + '</span>'
      + '<span class="r2-tn" style="color:' + bigColour + '">' + big + '</span>'
      + '<span class="r2-ts">' + small + '</span>' + bar + '</button>';
  }

  function callCard(o) {
    return '<button type="button" class="r2-call" data-r2-go="' + GO[o.go] + '" style="border-color:' + o.border + '">'
      + '<span class="r2-hd" style="gap:6px"><span class="r2-lb">' + o.label + '</span><span class="r2-cn">' + (o.number || '') + '</span></span>'
      + '<span class="r2-word" style="color:' + o.colour + '">' + o.word + '</span>' + o.visual + '</button>';
  }
  function callState(c) {
    /* (e) late: the time replaces the small figure, in amber; missing: a dash and "no reading". */
    if (!has(c) || c.state === 'no_reading') return { word: '\u2014', colour: GREY, number: MISSING, missing: true };
    if (c.state === 'stale') return { stale: '<span style="color:' + AMBER + '">' + esc(lateTime(c.as_of)) + '</span>' };
    return {};
  }
  function premiumWord(w) { return String(w || '').replace(/^PREMIUM\s+/i, ''); }
  function callsHtml(calls) {
    var mm = calls.market_mix, rg = calls.regime, cr = calls.crowd, pr = calls.premium;
    var out = [];
    var s = callState(mm);
    out.push(callCard({ label: 'BIAS', go: 'sectors', number: s.number || s.stale || (num((mm || {}).position) != null ? mm.position : ''),
      word: s.word || esc(mm.word), colour: s.colour || (s.stale ? GREY : leanHex(mm.lean)),
      border: s.missing || s.stale ? LINE : alpha(leanHex(mm.lean) === WHITE ? LINE : leanHex(mm.lean), '73'),
      visual: dial(s.missing ? null : num(mm.position), !!s.stale) }));
    s = callState(rg);
    out.push(callCard({ label: 'REGIME', go: 'levels', number: s.number || s.stale || (num((rg || {}).number) != null ? 'DAY ' + rg.number : ''),
      word: s.word || esc(rg.word), colour: s.colour || (s.stale ? GREY : leanHex(rg.lean)),
      border: s.missing || s.stale || leanHex((rg || {}).lean) === WHITE ? LINE : alpha(leanHex(rg.lean), '73'),
      visual: s.missing ? ribbon([], 0) : ribbon(rg.ribbon, rg.number, !!s.stale) }));
    s = callState(cr);
    var f = (cr || {}).fact || {};
    out.push(callCard({ label: 'CROWD', go: 'vol', number: s.number || s.stale || (num(f.extreme) != null && num(f.of) != null ? f.extreme + ' OF ' + f.of : ''),
      word: s.word || esc(cr.word), colour: s.colour || (s.stale ? GREY : leanHex(cr.lean)),
      border: s.missing || s.stale || leanHex((cr || {}).lean) === WHITE ? LINE : alpha(leanHex(cr.lean), '73'),
      visual: s.missing ? crowdBar(null, null) : crowdBar(num((cr.positions || {})['PUT/CALL']), num((cr.positions || {}).FUTURES), !!s.stale) }));
    s = callState(pr);
    var pf = (pr || {}).fact || {};
    out.push(callCard({ label: 'PREMIUM', go: 'vol',
      number: s.number || s.stale || (num(pf.implied) != null && num(pf.realized) != null ? num(pf.implied).toFixed(1) + ' / ' + num(pf.realized).toFixed(1) : ''),
      word: s.word || esc(premiumWord(pr.word)), colour: s.colour || (s.stale ? GREY : leanHex(pr.lean)),
      border: s.missing || s.stale || leanHex((pr || {}).lean) === WHITE ? LINE : alpha(leanHex(pr.lean), '73'),
      visual: premiumBar(s.missing ? null : num(pr.position), s.stale || leanHex((pr || {}).lean) === WHITE ? GREY : leanHex((pr || {}).lean)) }));
    return '<div class="r2-calls">' + out.join('') + '</div>';
  }

  var TIDE_SHORT = { 'BULL FLOW': 'BULL', 'BEAR FLOW': 'BEAR', 'TWO-WAY': 'TWO-WAY', 'PREMIUM SELLING': 'SELLING' };
  function tideColour(w) { return w === 'BULL FLOW' ? LIME : w === 'BEAR FLOW' ? RED : w === 'PREMIUM SELLING' ? TEAL : WHITE; }
  function flowMini(tape) {
    var t = (tape || {}).tide;
    var right, bar = centreBar(0, GREY), dim = false;
    if (!has(t) || t.state === 'no_reading') right = MISSING;
    else if (shut(t)) { right = CLOSE; dim = true; }
    else {
      var w = TIDE_SHORT[t.word] || '', n = num(t.net);
      var c = tideColour(t.word);
      if (t.state === 'stale') c = GREY;
      right = '<span style="color:' + c + '">' + w + (n != null ? ' ' + money(n, true) : '') + '</span>';
      if (late(t)) bar = '<span class="r2-ts" style="color:' + AMBER + '">' + esc(lateTime(t.as_of)) + '</span>';   // its time takes the bar's place
      else if (n != null) bar = centreBar(n / 250e6, c);
    }
    return '<button type="button" class="r2-mini' + (dim ? ' r2-asleep' : '') + '" data-r2-go="2">'
      + '<span class="r2-hd"><span class="r2-lb">FLOW</span><span class="r2-mv">' + right + '</span></span>' + bar + '</button>';
  }
  function breadthTone(v) { return v >= 60 ? LIME : v <= 40 ? RED : TEAL; }
  function lastSession(home) {
    if (home.last_session) return String(home.last_session).slice(0, 10);
    var c = home.calls || {}, cands = [(c.regime || {}).settled, (c.premium || {}).settled, ((home.tape || {}).sectors || {}).close_date];
    return cands.filter(Boolean).map(function (d) { return String(d).slice(0, 10); }).sort().pop() || null;
  }
  function breadthVals(home) {
    var tape = home.tape || {}, b = tape.breadth, a = tape.above_50dma;
    if (has(b) && b.state !== 'no_reading') return { v: [num(b.d20), num(b.d50), num(b.d200)], date: b.date, state: b.state };
    if (has(a) && a.state !== 'no_reading' && num(a.pct) != null) return { v: [null, num(a.pct), null], date: a.date, state: a.state };
    return null;
  }
  function breadthMini(home) {
    var b = breadthVals(home);
    var right, bars = '', old = false;
    if (!b) right = MISSING;
    else {
      old = !!(b.date && lastSession(home) && String(b.date).slice(0, 10) < lastSession(home));
      var grey = old || late(b);
      right = '<span' + (grey ? ' style="color:' + GREY + '"' : '') + '>'
        + b.v.map(function (v) { return v == null ? '\u2014' : String(Math.round(v)); }).join(' ') + '</span>';
      /* (b)6: with its day the line is the card's longest, so both ends give a little at 360 px. */
      if (old) right = '<span style="color:' + AMBER + ';font-size:11px;letter-spacing:-0.2px;margin-right:4px">' + wd(b.date) + '</span>' + right;
      bars = b.v.map(function (v) {
        return '<span class="r2-fb">' + (v == null ? '' : '<i style="width:' + clamp(v, 0, 100) + '%;background:' + (grey ? GREY : breadthTone(v)) + '"></i>') + '</span>';
      }).join('');
    }
    return '<button type="button" class="r2-mini" data-r2-go="3">'
      + '<span class="r2-hd"' + (old ? ' style="gap:4px"' : '') + '><span class="r2-lb"' + (old ? ' style="letter-spacing:0.8px"' : '') + '>BREADTH</span><span class="r2-mv">' + right + '</span></span>'
      + '<span class="r2-fbs">' + bars + '</span></button>';
  }
  /* (b)8: a sector's shade is its share of the day's largest move, which counts as 2.6% at least, so
     a quiet day stays pale and on a big day the tiles still differ. */
  function dayTop(rows) { return Math.max.apply(null, rows.map(function (r) { return Math.abs(r.p); }).concat([2.6])); }
  function cellBg(p, top) {
    if (p == null || p === 0) return LINE;
    /* R-IV.1648(h)19: white figures must stay readable on the strongest shade, and lime is the brighter. */
    var a = 0.10 + (p > 0 ? 0.40 : 0.60) * Math.min(1, Math.abs(p) / (top || 2.6));
    return p > 0 ? 'rgba(124,255,107,' + a.toFixed(2) + ')' : 'rgba(255,92,51,' + a.toFixed(2) + ')';
  }
  function sectorsCard(home) {
    var s = (home.tape || {}).sectors;
    if (!has(s)) return '';
    if (s.state === 'no_reading' || !(s.rows || []).length) {
      return '<button type="button" class="r2-card r2-tight" data-r2-go="3">' + hd('SECTORS', MISSING) + '</button>';
    }
    var rows = s.rows.filter(function (r) { return has(r) && num(r.pct) != null; })
      .map(function (r) { return { sym: r.symbol, p: num(r.pct) }; });
    if (num(s.spy) != null) rows.push({ sym: 'SPY', p: num(s.spy), spy: true });
    rows.sort(function (a, b) { return b.p - a.p; });
    var right = num(s.beating) != null && num(s.of) != null ? s.beating + ' of ' + s.of + ' beat SPY' : '';
    var top = dayTop(rows);
    return '<button type="button" class="r2-card r2-tight' + asleep(s) + '" data-r2-go="3">' + hd('SECTORS', stateRight(s) || right)
      + '<span class="r2-cells">' + rows.map(function (r) {
        return '<span style="background:' + (late(s) ? LINE + ';color:' + GREY : cellBg(r.p, top)) + (r.spy ? ';border-color:' + tone(s, WHITE) : '') + '"><b>' + esc(r.sym) + '</b>' + signedPct(r.p, 1) + '</span>';
      }).join('') + '</span></button>';
  }
  function openMapCard(home) {
    var o = home.open_map;
    if (!has(o)) return '';
    var word = VALUE_WORDS[o.word] ? '<span style="color:' + VALUE_WORDS[o.word] + '">' + o.word + '</span>' : '';
    word = stateRight(o) || word;
    return '<button type="button" class="r2-card r2-tight r2-om' + asleep(o) + '" data-r2-go="6">' + hd('IF IT OPENED NOW', word, 'font-size:12px;font-weight:600')
      + (o.state === 'no_reading' ? '' : rangeMap(o)) + '</button>';
  }
  var WORLD_CITIES = ['Tokyo', 'Hong Kong', 'Frankfurt', 'London', 'Paris', 'Sydney', 'Seoul', 'Europe'];
  function worldCard(home) {
    var w = home.world;
    if (!has(w)) return '';
    if (w.state === 'no_reading' || !(w.rows || []).length) return '<button type="button" class="r2-card r2-tight" data-r2-go="1">' + hd('WORLD', MISSING) + '</button>';
    var rows = w.rows.filter(has).slice(0, 5);
    var open = rows.filter(function (r) { return r.open && WORLD_CITIES.indexOf(r.city) >= 0; })
      .map(function (r) { return r.city; }).filter(function (c, i, a) { return a.indexOf(c) === i; });
    return '<button type="button" class="r2-card r2-tight" data-r2-go="1">' + hd('WORLD', open.length ? esc(open.join(', ')) + ' open' : '')
      + '<span class="r2-cells r2-c' + rows.length + '">' + rows.map(function (r) {
        var p = num(r.pct);
        return '<span style="background:' + (late(r) ? LINE + ';color:' + GREY : cellBg(p)) + (r.open ? ';border-color:' + tone(r, WHITE) : '') + '"><b>' + esc(String(r.name || '').slice(0, 7)) + '</b>'
          + (p == null ? '\u2014' : signedPct(p, 1)) + '</span>';
      }).join('') + '</span></button>';
  }
  /* Report names; "FOMC 2pm" (ET, from the event strip) is written in Mountain time. */
  function reportLabel(lb) {
    var m = /^(.*?)\s*(\d{1,2})(am|pm)$/i.exec(String(lb || ''));
    if (!m) return String(lb || '');
    var h = Number(m[2]) % 12 + (m[3].toLowerCase() === 'pm' ? 12 : 0) - 2;
    return m[1] + ', ' + ((h % 12) || 12) + (h < 12 ? ' AM' : ' PM') + ' MT';
  }
  /* "closes 1:00 PM ET today" -> the MT clock (ET and MT change clocks on the same days). */
  function etWordsToMt(words) {
    var m = /(\d{1,2}):(\d\d)\s*(AM|PM)\s*ET/i.exec(String(words || ''));
    if (!m) return null;
    var h = Number(m[1]) % 12 + (m[3].toUpperCase() === 'PM' ? 12 : 0) - 2;
    return ((h % 12) || 12) + (m[2] !== '00' ? ':' + m[2] : '') + (h < 12 ? ' AM' : ' PM') + ' MT';
  }
  function nextDates(home) {
    var n = home.next || {};
    if (Array.isArray(n.dates)) return n.dates.filter(has);
    var out = [];
    var td = n.today;
    if (okish(td) && td.words) {
      if (/holiday/i.test(td.words)) out.push({ date: td.date, kind: 'closed' });
      else { var t = etWordsToMt(td.words); if (t) out.push({ date: td.date, kind: 'half_day', mt: t }); }
    }
    ['macro', 'fed'].forEach(function (k) { if (okish(n[k]) && n[k].date) out.push({ date: n[k].date, kind: 'report', label: n[k].label }); });
    if (okish(n.opex) && n.opex.date) out.push({ date: n.opex.date, kind: 'report', label: 'OpEx' });
    out.sort(function (a, b) { return a.date < b.date ? -1 : a.date > b.date ? 1 : 0; });
    return out.filter(function (d, i, a) { return !i || d.date !== a[i - 1].date || d.label !== a[i - 1].label; });
  }
  function dateWords(d) {
    if (d.kind === 'closed') return 'Closed';
    if (d.kind === 'half_day') {
      var t = d.mt || (d.close_at ? mt(d.close_at) : '');
      return 'Half day' + (t ? ', ' + t : '');
    }
    return esc(reportLabel(d.label));
  }
  function nextStrip(home) {
    var list = nextDates(home).slice(0, 2);
    if (!list.length) return '';
    /* A weekday alone names the coming week; a date further out also carries its day of month. */
    var today = Date.parse(etDate(ms(home.built_at) || Date.now()) + 'T12:00:00Z');
    return '<button type="button" class="r2-strip" data-r2-go="7">' + list.map(function (d) {
      var far = Date.parse(String(d.date).slice(0, 10) + 'T12:00:00Z') - today > 6 * 86400000;
      return '<span><span class="r2-sd">' + wd(d.date) + (far ? ' ' + dayNum(d.date) : '') + '</span><span class="r2-st">' + dateWords(d) + '</span></span>';
    }).join('') + '</button>';
  }
  function alarmBand(a) {
    var down = a.side === 'down';
    var bg = down ? RED : LIME, ink = down ? '#1a0500' : '#061a00';
    var p = num(a.pct), x = num(a.usual_x);
    var top = '<span class="r2-hd"><span class="r2-ab">' + 'S&amp;P' + ' ' + (p == null ? '' : signedPct(p, 1)) + '</span>'
      + '<span class="r2-ax">' + (x == null ? '' : x.toFixed(1) + '\u00d7 A NORMAL DAY') + '</span></span>';
    var ruler = '';
    if (down && p != null) {
      ruler = '<span class="r2-ruler" role="img" aria-label="halts 7 13 20" style="color:' + ink + '">'
        + abs('left:0;right:0;top:3px;height:5px;border-radius:3px;background:' + ink + '40')
        + abs('left:0;width:' + clamp(Math.abs(p) / 20 * 100, 0, 100).toFixed(1) + '%;top:3px;height:5px;border-radius:3px;background:' + ink)
        + abs('left:35%;top:0;width:2px;height:11px;background:' + ink) + abs('left:65%;top:0;width:2px;height:11px;background:' + ink)
        + abs('right:0;top:0;width:2px;height:11px;background:' + ink)
        + '<span style="position:absolute;left:calc(35% - 8px);top:10px">' + MINUS + '7</span>'
        + '<span style="position:absolute;left:calc(65% - 11px);top:10px">' + MINUS + '13</span>'
        + '<span style="position:absolute;right:0;top:10px">' + MINUS + '20 HALT</span></span>';
    }
    return '<button type="button" class="r2-alarm" data-r2-go="6" style="background:' + bg + ';color:' + ink + ';box-shadow:0 0 22px ' + bg + '66">' + top + ruler + '</button>';
  }
  function triad(a, down) {
    var cv = a.curve || {}, se = a.sectors || {}, bo = a.bonds || {};
    var cells = [];
    var r = num(cv.ratio);
    var cword = cv.word === 'STRESS' || cv.word === 'CALM' ? cv.word : (r != null ? (r >= 1 ? 'STRESS' : 'CALM') : null);
    cells.push(['CURVE', 5, cword, cword === 'STRESS' ? RED : WHITE,
      r == null ? '' : fillBar((r - 0.6) / 0.6 * 100, cword === 'STRESS' ? RED : GREY, (1 - 0.6) / 0.6 * 100)]);
    var sw = se.word === 'ONE TRADE' || se.word === 'MIXED' ? se.word : null;
    var sc = sw === 'ONE TRADE' ? (down ? RED : LIME) : WHITE;
    cells.push(['SECTORS', 3, sw, sc, num(se.same_way) != null && num(se.of) ? fillBar(se.same_way / se.of * 100, sw === 'ONE TRADE' ? sc : GREY, 10 / 11 * 100) : '']);
    /* R-IV.1648(h)18: bonds beside a fall in stocks and beside a rise have their own words. */
    var tones = { 'CUSHION': LIME, 'RISING TOO': LIME, 'FALLING TOO': RED, 'FALLING': WHITE, 'FLAT': WHITE };
    var bw = tones[bo.word] ? bo.word : null;
    var bc = bw ? tones[bw] : WHITE;
    /* Bonds rising = yields falling: the bar leans with the bond, from the 30-year yield's change. */
    var bfrac = num(bo.pct) != null ? num(bo.pct) / 2.5 : num(bo.yield_30y_change_bp) != null ? -num(bo.yield_30y_change_bp) / 25 : null;
    cells.push(['BONDS', 4, bw, bc, bfrac != null ? centreBar(bfrac, bc === WHITE ? GREY : bc) : '']);
    return '<div class="r2-triad">' + cells.map(function (c) {
      return '<button type="button" class="r2-tri" data-r2-go="' + c[1] + '"><span class="r2-lb">' + c[0] + '</span>'
        + '<span class="r2-tw" style="color:' + c[3] + '">' + (c[2] || MISSING) + '</span>' + c[4] + '</button>';
    }).join('') + '</div>';
  }
  function slowReads(calls) {
    var w = [(calls.market_mix || {}).word, (calls.regime || {}).word, (calls.crowd || {}).word, premiumWord((calls.premium || {}).word)];
    return '<div class="r2-slow"><span class="r2-lb" style="color:' + DIM + '">SLOW READS</span><span class="r2-sw">'
      + w.map(function (x) { return '<span>' + esc(x || '\u2014') + '</span>'; }).join('') + '</span></div>';
  }
  /* (b)3: before the first good answer, the frame's own empty boxes and no words. */
  function box(cls, h) { return '<span class="' + cls + '" aria-hidden="true"' + (h ? ' style="height:' + h + 'px"' : '') + '></span>'; }
  function times(n, html) { return new Array(n + 1).join(html); }
  function emptyHome() {
    return '<div class="r2-calls">' + times(4, box('r2-call')) + '</div><div class="r2-tiles">' + times(9, box('r2-tile')) + '</div>'
      + '<div class="r2-pair">' + times(2, box('r2-mini')) + '</div>' + box('r2-card r2-tight', 98) + box('r2-strip');
  }
  var EMPTY = { futures: [214, 316], flow: [172, 160, 190], sectors: [340, 82, 62], rates: [186, 0], vol: [156, 122, 154],
    levels: [136, 136, 136, 97], next: [262, 260] };
  function emptyScreen(name) {
    return EMPTY[name].map(function (h) {
      return h ? box('r2-card', h) : '<div class="r2-tiles">' + times(9, box('r2-tile')) + '</div>';
    }).join('');
  }
  function homeHtml(home) {
    if (!has(home) || home.state !== 'ok') return emptyHome();
    var by = tileMap(home), regular = inSession(home);
    var a = has(home.alarm) && home.alarm.on ? home.alarm : null;
    var slot6 = regular && by.credit ? 'credit' : 'btc';
    var order = ['spx', 'ndx', 'rut', 'vix', 'tnx', slot6, 'oil', 'dxy', 'gold'];
    var tiles = '<div class="r2-tiles">' + order.map(function (k) { return tileHtml(k, by[k], home, !!a); }).join('') + '</div>';
    var middle = regular
      ? '<div class="r2-pair">' + flowMini(home.tape) + breadthMini(home) + '</div>' + sectorsCard(home)
      : openMapCard(home) + worldCard(home);
    if (a) return alarmBand(a) + tiles + triad(a, a.side === 'down') + middle + slowReads(home.calls || {});
    return callsHtml(home.calls || {}) + tiles + middle + nextStrip(home);
  }

  /* ── Swipe screens ──────────────────────────────────────────────────────────────────────── */
  function stateRight(o) {
    if (!has(o)) return '';
    if (o.state === 'no_reading') return MISSING;
    if (o.state === 'stale') return '<span style="color:' + AMBER + '">' + esc(lateTime(o.as_of)) + '</span>';
    if (o.state === 'closed') return CLOSE;
    return null;
  }
  function rowsOf(o) { return has(o) && Array.isArray(o.rows) ? o.rows.filter(has) : []; }

  /* R-IV.1690: each market by the fund that stands in for it. */
  var MARKET_NAMES = { SPY: 'S&amp;P', QQQ: 'Nasdaq', IWM: 'Russell', DIA: 'Dow', USO: 'Oil', GLD: 'Gold', SLV: 'Silver',
    UNG: 'Nat gas', IEF: '10-yr note', BTC: 'Bitcoin' };
  function futRow(r, mid) {
    var sym = String(r.symbol || '');
    var p = num(r.pct), last = num(r.last);
    var bad = r.state === 'no_reading';
    var right = bad ? '<span class="r2-rn">\u2014</span><span class="r2-rs" style="color:' + AMBER + '">no reading</span>'
      : '<span class="r2-rn" style="color:' + (r.state === 'stale' ? GREY : WHITE) + '">' + (p == null ? '\u2014' : signedPct(p, 2)) + '</span>'
        + '<span class="r2-rs"' + (r.state === 'stale' ? ' style="color:' + AMBER + '">' + esc(lateTime(r.as_of)) : '>' + (shut(r) ? CLOSE : price2(last))) + '</span>';
    return '<div class="r2-frow' + asleep(r) + '"><span class="r2-fname"><span>' + (MARKET_NAMES[sym] || esc(sym)) + '</span><span class="m r2-fsym">' + esc(sym) + '</span></span>'
      + '<span class="r2-fmid">' + (bad ? '' : mid) + '</span><span class="r2-fval">' + right + '</span></div>';
  }
  function nightBar(r) {
    var yl = num(r.y_low), yh = num(r.y_high), nl = num(r.night_low), nh = num(r.night_high), c = num(r.close), n = num(r.last);
    /* R-IV.1650(d): with neither yesterday's range nor the night's there is nothing to place a price
       in, and a lone tick and dot at the two ends would read as a range. */
    if ((yl == null || yh == null) && (nl == null || nh == null)) return '';
    var v = [nl, nh, yl, yh, c, n].filter(function (x) { return x != null; });
    var lo = Math.min.apply(null, v), hi = Math.max.apply(null, v);
    if (hi <= lo) hi = lo + 1;
    var x = function (p) { return (p - lo) / (hi - lo) * 100; };
    return '<span class="r2-nbar" role="img" aria-label="range">'
      + (yl != null && yh != null ? abs('left:' + x(yl).toFixed(1) + '%;width:' + (x(yh) - x(yl)).toFixed(1) + '%;top:6px;height:4px;border-radius:2px;background:' + NAVY) : '')
      + (nl != null && nh != null ? abs('left:' + x(nl).toFixed(1) + '%;width:' + Math.max(x(nh) - x(nl), 1).toFixed(1) + '%;top:4px;height:8px;border-radius:2px;background:' + tone(r, TEAL) + '80') : '')
      + (c != null ? abs('left:' + x(c).toFixed(1) + '%;top:1px;width:1px;height:14px;background:' + GREY) : '')
      + (n != null ? abs('left:calc(' + x(n).toFixed(1) + '% - 5px);top:3px;width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:' + tone(r, WHITE) + ';border:2px solid ' + CARD) : '')
      + '</span>';
  }
  function futuresHtml(d) {
    var out = '';
    if (has(d.indexes)) {
      var legend = '<span class="r2-leg"><i style="width:12px;height:7px;background:' + TEAL + '80"></i>night</span>'
        + '<span class="r2-leg" style="margin-left:9px"><i style="width:12px;height:4px;background:' + NAVY + '"></i>last session</span>';
      out += '<section class="r2-card r2-list">' + hd('INDEXES', stateRight(d.indexes) || legend)
        + '<div>' + rowsOf(d.indexes).slice(0, 4).map(function (r) { return futRow(r, nightBar(r)); }).join('') + '</div></section>';
    }
    if (has(d.others)) {
      out += '<section class="r2-card r2-list">' + hd('EVERYTHING ELSE', stateRight(d.others) || 'since the close')
        + '<div>' + rowsOf(d.others).slice(0, 6).map(function (r) {
          /* R-IV.1661: two or three points after the close all draw the same rise, so fewer than eight draw nothing. */
          var pts = (r.spark || []).length < 8 ? '' : poly(r.spark, 112, 18, 1);
          return futRow(r, pts ? '<svg aria-hidden="true" width="112" height="18" viewBox="0 0 112 18" fill="none" stroke="' + GREY + '" stroke-width="1.4" stroke-linejoin="round" stroke-linecap="round"><polyline points="' + pts + '"/></svg>' : '');
        }).join('') + '</div></section>';
    }
    return out;
  }

  function flowHtml(d) {
    var out = '';
    var t = d.tide;
    if (has(t)) {
      var st = stateRight(t);
      var w = t.word in TIDE_SHORT ? t.word : '';
      var c = t.state === 'stale' ? GREY : tideColour(w);
      var n = num(t.net);
      var calls = (t.calls || []).map(num), puts = (t.puts || []).map(num);
      var all = calls.concat(puts).filter(function (v) { return v != null; }).concat([0]);
      var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), rng = hi - lo || 1;
      var y = function (v) { return (4 + 84 * (1 - (v - lo) / rng)).toFixed(1); };
      var line = function (s, col) {
        var v = s.filter(function (x) { return x != null; });
        if (v.length < 2) return '';
        var step = 312 / (v.length - 1);
        return '<polyline points="' + v.map(function (p, i) { return (i * step).toFixed(1) + ',' + y(p); }).join(' ')
          + '" stroke="' + col + '" stroke-width="2" fill="none" stroke-linejoin="round"/>';
      };
      var chart = calls.length > 1 || puts.length > 1
        ? '<svg role="img" aria-label="tide" width="100%" height="92" viewBox="0 0 312 92" preserveAspectRatio="none">'
          + '<line x1="0" x2="312" y1="' + y(0) + '" y2="' + y(0) + '" stroke="' + DIM + '" stroke-width="1" stroke-dasharray="3 4"/>'
          + line(calls, tone(t, LIME)) + line(puts, tone(t, RED)) + '</svg>' : '';
      out += '<section class="r2-card' + asleep(t) + '">' + hd('TIDE', st || '<span style="color:' + LIME + '">calls</span>&nbsp; <span style="color:' + RED + '">puts</span>')
        /* R-IV.1661: PREMIUM SELLING at full size leaves no room for its number at 360 px. */
        + (t.state === 'no_reading' ? '' : '<span class="r2-hd"><span class="r2-big" style="' + (w.length > 10 ? 'font-size:21px;' : '') + 'color:' + c + '">' + (w || '\u2014') + '</span>'
          + '<span class="r2-bn" style="white-space:nowrap;color:' + c + '">' + (n == null ? '' : money(n, true)) + '</span></span>' + chart)
        + '</section>';
    }
    var mv = d.movers;
    if (has(mv)) {
      var up = (mv.up || []).filter(has).slice(0, 5), dn = (mv.down || []).filter(has).slice(0, 5);
      var mx = Math.max.apply(null, up.concat(dn).map(function (r) { return Math.abs(num(r.net) || 0); }).concat([1]));
      var col = function (rows, colour) {
        return '<span class="r2-mcol">' + rows.map(function (r) {
          var v = Math.abs(num(r.net) || 0);
          return '<span class="r2-mrow"><span class="m r2-msym">' + esc(r.symbol) + '</span><span class="r2-mbar"><i style="width:' + (v / mx * 100).toFixed(0) + '%;background:' + colour + '"></i></span>'
            + '<span class="m r2-mval">' + Math.round(v / 1e6) + '</span></span>';
        }).join('') + '</span>';
      };
      var uni = num(mv.universe);
      out += '<section class="r2-card' + asleep(mv) + '">' + hd('WHO MOVES THE TIDE', stateRight(mv) || ((uni ? uni + ' names&nbsp; ' : '') + '$M'))
        + (mv.state === 'no_reading' ? '' : '<span class="r2-mgrid">' + col(up, tone(mv, LIME)) + col(dn, tone(mv, RED)) + '</span>') + '</section>';
    }
    var pr = d.prints;
    if (has(pr)) {
      var SIDE = { calls_bought: ['Calls bought', LIME], puts_bought: ['Puts bought', RED], calls_sold: ['Calls sold', RED], puts_sold: ['Puts sold', LIME] };
      var STATUS = { opened: ['OPENED', TEAL], closed: ['CLOSED', GREY], unclear: ['UNCLEAR', AMBER] };
      var today = etDate(ms(d.built_at) || Date.now());
      var day = pr.day ? (String(pr.day).slice(0, 10) === prevWeekday(today) ? 'yesterday' : wd(pr.day) + ' ' + dayNum(pr.day)) : '';
      out += '<section class="r2-card r2-list' + asleep(pr) + '">' + hd('BIG PRINTS', stateRight(pr) || day) + '<div>'
        + rowsOf(pr).slice(0, 4).map(function (r) {
          var s = SIDE[r.side], k = STATUS[r.status];
          if (!s) return '';
          return '<div class="r2-prow"><span class="m r2-psym">' + esc(r.symbol) + '</span><span class="r2-pside" style="color:' + tone(pr, s[1]) + '">' + s[0] + '</span>'
            + '<span class="m r2-pval">' + (num(r.premium) != null ? money(num(r.premium), false) : '') + '</span>'
            + '<span class="m r2-pst" style="color:' + (k ? tone(pr, k[1]) : GREY) + '">' + (k ? k[0] : '') + '</span></div>';
        }).join('') + '</div></section>';
    }
    return out;
  }

  var SECTOR_NAMES = { XLI: 'Industrials', XLK: 'Tech', XLRE: 'Real estate', XLB: 'Materials', XLV: 'Health',
    XLU: 'Utilities', XLP: 'Staples', XLF: 'Financials', XLY: 'Consumer', XLC: 'Media', XLE: 'Energy', SPY: 'S&amp;P 500' };
  var LEADS = [['equal', 'EQUAL'], ['small', 'SMALL'], ['spenders', 'SPENDERS'], ['chips', 'CHIPS'], ['copper', 'COPPER']];
  function arrow(v, grey) {
    if (v > 0.25) return '<svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="' + (grey ? GREY : LIME) + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9l4-5 4 5"/></svg>';
    if (v < -0.25) return '<svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="' + (grey ? GREY : RED) + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 5l4 5 4-5"/></svg>';
    return '<svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="' + GREY + '" stroke-width="2" stroke-linecap="round"><path d="M2 7h10"/></svg>';
  }
  function aboveCard(a, lastSess, label) {
    if (!has(a)) return '';
    var old = a.date && lastSess && String(a.date).slice(0, 10) < lastSess, grey = old || late(a);
    var right = stateRight(a) || (a.date ? '<span' + (old ? ' style="color:' + AMBER + '"' : '') + '>' + wd(a.date).charAt(0) + wd(a.date).slice(1).toLowerCase() + ' close</span>' : '');
    return '<section class="r2-card' + asleep(a) + '">' + hd(label, right)
      + (a.state === 'no_reading' ? '' : '<span class="r2-above">' + [['20-day', a.d20], ['50-day', a.d50], ['200-day', a.d200]].map(function (x) {
        var v = num(x[1]);
        return '<span><span class="r2-hd"><span class="r2-hr">' + x[0] + '</span><span class="m" style="font-size:12px' + (grey ? ';color:' + GREY : '') + '">' + (v == null ? '\u2014' : Math.round(v) + '%') + '</span></span>'
          + '<span class="r2-fb">' + (v == null ? '' : '<i style="width:' + clamp(v, 0, 100) + '%;background:' + (grey ? GREY : breadthTone(v)) + '"></i>') + '</span></span>';
      }).join('') + '</span>') + '</section>';
  }
  function sectorsHtml(d) {
    var out = '';
    if (has(d.today)) {
      var rows = rowsOf(d.today).filter(function (r) { return num(r.pct) != null; })
        .map(function (r) { return { sym: r.symbol, p: num(r.pct), vs: r.vs_spy_20d }; });
      var spy = has(d.today.spy) ? num(d.today.spy.pct) : num(d.today.spy);
      if (spy != null) rows.push({ sym: 'SPY', p: spy, spy: true });
      rows.sort(function (a, b) { return b.p - a.p; });
      var legend = '<span class="r2-leg"><i style="width:8px;height:8px;border-radius:50%;background:' + LIME + '"></i><i style="width:8px;height:8px;border-radius:50%;background:' + RED + '"></i>20 days vs SPY</span>';
      var top = dayTop(rows);
      /* (b)10: no dots, no legend for them. */
      var dotted = rows.some(function (r) { return r.vs === 'ahead' || r.vs === 'behind'; });
      out += '<section class="r2-card' + asleep(d.today) + '">' + hd('TODAY', stateRight(d.today) || (dotted ? legend : ''))
        + '<span class="r2-stiles">' + rows.slice(0, 12).map(function (r) {
          var dot = r.vs === 'ahead' ? tone(d.today, LIME) : r.vs === 'behind' ? tone(d.today, RED) : null;
          return '<span class="r2-stile" style="background:' + (late(d.today) ? LINE + ';color:' + GREY : cellBg(r.p, top)) + (r.spy ? ';border-color:' + tone(d.today, WHITE) : '') + '">'
            + (dot ? '<i style="background:' + dot + '"></i>' : '')
            + '<span><span class="m" style="font-size:12px">' + esc(r.sym) + '</span><span class="r2-sname">' + (SECTOR_NAMES[r.sym] || '') + '</span></span>'
            + '<span class="m r2-sp">' + signedPct(r.p, 2) + '</span></span>';
        }).join('') + '</span></section>';
    }
    if (has(d.leads)) {
      var by = {};
      rowsOf(d.leads).forEach(function (r) { by[r.key] = num(r.value); });
      out += '<section class="r2-card' + asleep(d.leads) + '">' + hd('WHO LEADS', stateRight(d.leads) || '20 days')
        + (d.leads.state === 'no_reading' ? '' : '<span class="r2-leads">' + LEADS.map(function (k) {
          var v = by[k[0]];
          return '<span>' + (v == null ? '<span style="height:14px"></span>' : arrow(v, late(d.leads))) + '<span class="r2-hr">' + k[1] + '</span><span class="m" style="font-size:11px">'
            + (v == null ? '\u2014' : (Math.abs(v) < 0.05 ? '0.0' : signed(v, 1))) + '</span></span>';
        }).join('') + '</span>') + '</section>';
    }
    out += aboveCard(d.above, lastSession(live.home || {}), 'ABOVE THEIR AVERAGE');
    return out;
  }

  /* (b)11: a number from before the last session carries its weekday, in the small line's own grey.
     FRED is a day or two behind by nature: not late, and not today's either. */
  function fromDay(o) {
    var last = lastSession(live.home || {});
    if (!has(o) || !o.as_of || !last) return '';
    var v = String(o.as_of), t = ms(v);
    var d = /^\d{4}-\d\d-\d\d$/.test(v) ? v : t != null ? etDate(t) : '';
    return d && d < last ? wd(d) + ' ' : '';
  }
  /* "TUE +11 in 20d" is one letter more than a tile holds at 360 px, so a dated line sits closer. */
  function dated(o, small) { var day = fromDay(o); return day ? '<span style="letter-spacing:-0.4px">' + day + small + '</span>' : small; }
  function macroTile(label, o, big, small) {
    if (!has(o)) return '';
    var ud = num(o.ud), colour = ud != null && Math.abs(ud) >= 2 ? TEAL : WHITE;
    if (o.state === 'no_reading') { big = '\u2014'; small = MISSING; colour = WHITE; }
    else if (late(o)) { colour = GREY; small = '<span style="color:' + AMBER + '">' + esc(lateTime(o.as_of)) + '</span>'; }
    else small = dated(o, small);
    var wide = label.length > 7;                               // no room for CLOSE beside it: it takes the small line
    if (shut(o) && wide) small = CLOSE;
    return '<span class="r2-tile' + asleep(o) + '"><span class="r2-tl">' + label + (shut(o) && !wide ? CLOSE : '') + '</span><span class="r2-tn" style="color:' + colour + '">' + big + '</span>'
      + '<span class="r2-ts">' + small + '</span>' + (o.state === 'no_reading' ? '' : usualBar(ud, colour === TEAL ? TEAL : GREY)) + '</span>';
  }
  function bpStr(v) { return v == null ? '' : signed(v, Math.abs(v) < 10 ? 1 : 0) + ' bp'; }
  function in20(v) { return v == null ? '' : signed(Math.round(v), -1) + ' in 20d'; }
  function rateTiles(d) {
    var t = [];
    var p = function (o, k) { return has(o) ? num(o[k]) : null; };
    t.push(macroTile('2-YEAR', d.two, p(d.two, 'pct') == null ? '\u2014' : p(d.two, 'pct').toFixed(2) + '%', bpStr(p(d.two, 'change_bp'))));
    t.push(macroTile('30-YEAR', d.thirty, p(d.thirty, 'pct') == null ? '\u2014' : p(d.thirty, 'pct').toFixed(2) + '%', bpStr(p(d.thirty, 'change_bp'))));
    var sw = has(d.s2s10) && ['flat', 'steep', 'inverted'].indexOf(d.s2s10.word) >= 0 ? d.s2s10.word : '';
    t.push(macroTile('2s10s', d.s2s10, p(d.s2s10, 'bp') == null ? '\u2014' : signed(Math.round(p(d.s2s10, 'bp')), -1), sw));
    t.push(macroTile('CREDIT', d.credit, p(d.credit, 'bp') == null ? '\u2014' : Math.round(p(d.credit, 'bp')) + ' bp', in20(p(d.credit, 'change_20d_bp'))));
    t.push(macroTile('REAL 10Y', d.real, p(d.real, 'pct') == null ? '\u2014' : p(d.real, 'pct').toFixed(2) + '%', in20(p(d.real, 'change_20d_bp'))));
    t.push(macroTile('BREAKEVEN', d.breakeven, p(d.breakeven, 'pct') == null ? '\u2014' : p(d.breakeven, 'pct').toFixed(2) + '%', in20(p(d.breakeven, 'change_20d_bp'))));
    t.push(macroTile('DOLLAR', d.dollar, price(p(d.dollar, 'last')), p(d.dollar, 'pct') == null ? '' : smallPct(p(d.dollar, 'pct'))));
    t.push(macroTile('YEN', d.yen, p(d.yen, 'last') == null ? '\u2014' : p(d.yen, 'last').toFixed(1), p(d.yen, 'pct') == null ? '' : smallPct(p(d.yen, 'pct'))));
    t.push(macroTile('GOLD', d.gold, price(p(d.gold, 'last')), p(d.gold, 'pct') == null ? '' : smallPct(p(d.gold, 'pct'))));
    t = t.filter(Boolean);
    return t.length ? '<div class="r2-tiles">' + t.join('') + '</div>' : '';
  }
  function ratesHtml(d) {
    var out = '';
    var ten = d.ten, cv = d.curve;
    if (has(ten) || has(cv)) {
      var st = has(ten) ? ten.state : 'ok';
      var tp = has(ten) ? num(ten.pct) : null, cb = has(ten) ? num(ten.change_bp) : null;
      var legend = 'today&nbsp; <span style="color:' + DIM + '">- - month ago</span>';
      var body = '';
      if (has(ten)) {
        body += '<span class="r2-hd"><span class="r2-huge" style="color:' + (st === 'stale' ? GREY : num(ten.ud) != null && Math.abs(num(ten.ud)) >= 2 ? TEAL : WHITE) + '">'
          + (st === 'no_reading' || tp == null ? '\u2014' : (ten.approx ? '\u2248' : '') + tp.toFixed(2) + '%') + '</span>'     // (c)15: as Home's tile
          + '<span class="m" style="font-size:15px;color:' + GREY + '">' + (stateRight(ten) || fromDay(ten) + bpStr(cb)) + '</span></span>'
          + usualBar(num(ten.ud), st !== 'stale' && num(ten.ud) != null && Math.abs(num(ten.ud)) >= 2 ? TEAL : GREY);
      }
      var tn = rowsOf({ rows: has(cv) ? cv.tenors : [] }).filter(function (x) { return num(x.today) != null; });
      if (tn.length >= 2) {
        var all = [];
        tn.forEach(function (x) { all.push(num(x.today)); if (num(x.month_ago) != null) all.push(num(x.month_ago)); });
        var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), rng = hi - lo || 1;
        var X = function (i) { return (14 + i * (278 / (tn.length - 1))).toFixed(0); };
        var Y = function (v) { return (8 + 54 * (1 - (v - lo) / rng)).toFixed(1); };
        var ago = tn.every(function (x) { return num(x.month_ago) != null; })
          ? '<polyline points="' + tn.map(function (x, i) { return X(i) + ',' + Y(num(x.month_ago)); }).join(' ') + '" stroke="' + DIM + '" stroke-width="2" fill="none" stroke-dasharray="4 4"/>' : '';
        body += '<svg role="img" aria-label="curve" width="100%" height="70" viewBox="0 0 306 70">' + ago
          + '<polyline points="' + tn.map(function (x, i) { return X(i) + ',' + Y(num(x.today)); }).join(' ') + '" stroke="' + tone(cv, TEAL) + '" stroke-width="2" fill="none"/>'
          + tn.map(function (x, i) { return '<circle cx="' + X(i) + '" cy="' + Y(num(x.today)) + '" r="4" fill="' + tone(cv, WHITE) + '"/>'; }).join('') + '</svg>'
          + '<span class="r2-ticks">' + tn.map(function (x) {
            return '<span><span class="r2-hr">' + esc(x.tenor) + '</span><span class="m" style="font-size:12px">' + num(x.today).toFixed(2) + '</span></span>';
          }).join('') + '</span>';
      }
      out += '<section class="r2-card' + asleep(ten) + '">' + hd('10-YEAR', legend) + body + '</section>';
    }
    return out + rateTiles(d);
  }

  function volHtml(d) {
    var out = '';
    var pm = d.premium;
    if (has(pm)) {
      var word = premiumWord(pm.word);
      word = ['CHEAP', 'FAIR', 'RICH'].indexOf(word) >= 0 ? word : '';
      var legend = '<span class="r2-leg"><i style="width:9px;height:9px;border-radius:50%;background:' + TEAL + '"></i>priced</span>'
        + '<span class="r2-leg" style="margin-left:9px"><i style="width:9px;height:9px;border-radius:50%;box-sizing:border-box;border:2px solid ' + GREY + '"></i>moved</span>';
      var X = function (v) { return clamp((v - 8) / 28 * 100, 0, 100); };
      /* (b)7: only CHEAP and RICH are notable. */
      out += '<section class="r2-card' + asleep(pm) + '">' + hd('PREMIUM', stateRight(pm) || legend)
        + (word ? '<span class="r2-big" style="color:' + tone(pm, word === 'FAIR' ? WHITE : TEAL) + '">' + word + '</span>' : '')
        + '<span class="r2-prem">' + rowsOf(pm).slice(0, 3).map(function (r) {
          var im = num(r.implied), re = num(r.realized);
          if (r.state === 'no_reading' || im == null || re == null) {
            return '<span class="r2-pr"><span class="m r2-prs">' + esc(r.symbol) + '</span><span class="r2-prt"><span style="position:absolute;left:0;right:0;top:4px;height:4px;border-radius:2px;background:' + TRACK2 + '"></span></span>'
              + '<span class="m r2-prv">' + MISSING + '</span></span>';
          }
          var a = X(im), b = X(re), lo = Math.min(a, b), c = late(pm) || late(r) ? GREY : TEAL;
          return '<span class="r2-pr"><span class="m r2-prs">' + esc(r.symbol) + '</span><span class="r2-prt" role="img" aria-label="' + esc(r.symbol) + ' ' + im.toFixed(1) + ' ' + re.toFixed(1) + '">'
            + abs('left:0;right:0;top:4px;height:4px;border-radius:2px;background:' + TRACK2)
            + abs('left:' + lo.toFixed(1) + '%;width:' + Math.abs(b - a).toFixed(1) + '%;top:4px;height:4px;background:' + c + '66')
            + abs('left:calc(' + b.toFixed(1) + '% - 6px);top:0;width:12px;height:12px;box-sizing:border-box;border-radius:50%;background:' + CARD + ';border:2px solid ' + GREY)
            + abs('left:calc(' + a.toFixed(1) + '% - 6px);top:0;width:12px;height:12px;border-radius:50%;background:' + c)
            + '</span><span class="m r2-prv"' + (c === GREY ? ' style="color:' + GREY + '"' : '') + '>' + im.toFixed(1) + ' / ' + re.toFixed(1) + '</span></span>';
        }).join('') + '</span></section>';
    }
    var cv = d.curve;
    if (has(cv)) {
      var pts = (cv.points || []).filter(function (p) { return has(p) && num(p.value) != null; });
      var byT = {};
      pts.forEach(function (p) { byT[p.tenor] = num(p.value); });
      var cw = byT['1M'] != null && byT['3M'] ? curveWord(byT['1M'] / byT['3M']) : null;
      var svg = '';
      if (pts.length >= 2) {
        var vs = pts.map(function (p) { return num(p.value); });
        var lo = Math.min.apply(null, vs), hi = Math.max.apply(null, vs), rng = hi - lo || 1;
        var X2 = function (i) { return (12 + i * (282 / (pts.length - 1))).toFixed(0); };
        var Y2 = function (v) { return (8 + 30 * (1 - (v - lo) / rng)).toFixed(1); };
        svg = '<svg role="img" aria-label="VIX curve" width="100%" height="46" viewBox="0 0 306 46" fill="none">'
          + '<polyline points="' + pts.map(function (p, i) { return X2(i) + ',' + Y2(num(p.value)); }).join(' ') + '" stroke="' + GREY + '" stroke-width="2"/>'
          + pts.map(function (p, i) { return '<circle cx="' + X2(i) + '" cy="' + Y2(num(p.value)) + '" r="4.5" fill="' + tone(cv, WHITE) + '"/>'; }).join('') + '</svg>'
          + '<span class="r2-ticks">' + pts.map(function (p) {
            return '<span><span class="r2-hr">' + esc(p.tenor) + '</span><span class="m" style="font-size:12px">' + num(p.value).toFixed(1) + '</span></span>';
          }).join('') + '</span>';
      }
      out += '<section class="r2-card' + asleep(cv) + '">' + hd('VIX CURVE', stateRight(cv) || curveWordHtml(cw)) + svg + '</section>';
    }
    var pmk = d.put_markup, ex = d.exit_cost;
    if (has(pmk) || has(ex)) {
      var mini = function (label, o, val, bar) {
        if (!has(o)) return '';
        /* The contract's states. Stale: the number stays, in grey, and its time takes the bar's
           place. Missing: a dash, and "no reading" in the bar's place. */
        var stale = o.state === 'stale', bad = o.state === 'no_reading';
        var right = bad ? '\u2014' : stale ? '<span style="color:' + GREY + '">' + val + '</span>' : stateRight(o) || val;
        var under = bad ? '<span class="r2-ts">' + MISSING + '</span>'
          : stale ? '<span class="r2-ts" style="color:' + AMBER + '">' + esc(lateTime(o.as_of)) + '</span>' : bar;
        return '<span class="r2-mini' + asleep(o) + '"><span class="r2-hd"><span class="r2-lb">' + label + '</span><span class="r2-mv">' + right + '</span></span>' + under + '</span>';
      };
      var pv = has(pmk) ? num(pmk.value) : null, us = has(pmk) ? num(pmk.usual) : null;
      var ev = has(ex) ? num(ex.value) : null;
      // Teal is "notable, no side": the server says so from 1.5 times normal (R-IV.1641(d)).
      var hot = has(ex) && ex.notable === true && ex.state !== 'stale';
      out += '<div class="r2-pair">'
        // The bar runs from its own usual. With no usual yet (under eight days stored) there is none.
        + mini('PUT MARKUP', pmk, pv == null ? '\u2014' : signed(pv, 1), pv == null || us == null ? '' : centreBar((pv - us) / Math.max(Math.abs(us), 1), GREY))
        + mini('EXIT COST', ex, ev == null ? '\u2014' : (hot ? '<span style="color:' + TEAL + '">' : '<span>') + ev.toFixed(1) + '\u00d7</span>', fillBar(ev == null ? 0 : ev / 2.5 * 100, hot ? TEAL : GREY, 40))
        + '</div>';
    }
    var cd = d.cheap_dear;
    if (has(cd)) {
      var ch = (cd.cheap || []).filter(has).slice(0, 5), de = (cd.dear || []).filter(has).slice(0, 5);
      var mxp = Math.max.apply(null, ch.concat(de).map(function (r) { return num(r.pct) || 0; }).concat([100]));
      var colh = function (title, rows, colour, tcol) {
        return '<span class="r2-mcol"><span class="m" style="font-size:11px;color:' + tcol + '">' + title + '</span>' + rows.map(function (r) {
          var v = num(r.pct) || 0;
          // A grey E: the company reports inside the option's 30 days, so the price has a known reason.
          return '<span class="r2-mrow"><span class="m r2-msym">' + esc(r.symbol) + (r.earnings ? '<span style="font-size:11px;color:' + GREY + '"> E</span>' : '') + '</span><span class="r2-mbar"><i style="width:' + (v / mxp * 100).toFixed(0) + '%;background:' + colour + '"></i></span>'
            + '<span class="m r2-mval">' + Math.round(v) + '%</span></span>';
        }).join('') + '</span>';
      };
      out += '<section class="r2-card' + asleep(cd) + '">' + hd('CHEAPEST AND DEAREST OPTIONS', stateRight(cd) || (num(cd.universe) ? cd.universe + ' names' : ''))
        + (cd.state === 'no_reading' ? '' : '<span class="r2-mgrid">' + colh('CHEAP', ch, tone(cd, TEAL), tone(cd, TEAL)) + colh('DEAR', de, GREY, GREY) + '</span>') + '</section>';
    }
    return out;
  }

  /* R-IV.1674: where each day's trade settled, five sessions side by side. Lime when both edges of value moved up
     from the day before, vermilion when both moved down, grey when one lies inside the other or the day before is
     missing. A missing day keeps its place empty. The dot is now. */
  function fiveSvg(d, now, W, H, dot) {
    var all = now == null ? [] : [now], step = (W - 14) / d.length;
    var has2 = function (x) { return x && num(x.val) != null && num(x.vah) != null; };
    d.filter(has2).forEach(function (x) { all.push(num(x.val), num(x.vah)); });
    var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), y = function (v) { return 7 + (hi - v) / (hi - lo || 1) * (H - 14); };
    return '<svg aria-hidden="true" width="100%" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '">' + d.map(function (x, i) {
      if (!has2(x)) return '';
      var p = has2(d[i - 1]) ? d[i - 1] : null, up = p && num(x.val) > num(p.val) && num(x.vah) > num(p.vah), down = p && num(x.val) < num(p.val) && num(x.vah) < num(p.vah);
      return '<rect x="' + (i * step + 1.5).toFixed(1) + '" y="' + y(num(x.vah)).toFixed(1) + '" width="' + (step - 3).toFixed(1) + '" height="' + Math.max(2, y(num(x.val)) - y(num(x.vah))).toFixed(1)
        + '" rx="2" fill="' + (up ? LIME : down ? RED : SLATE) + '" opacity="' + (up || down ? 0.55 : 0.6) + '"/>';
    }).join('') + (now == null ? '' : '<line x1="0" x2="' + (W - 12) + '" y1="' + y(now).toFixed(1) + '" y2="' + y(now).toFixed(1) + '" stroke="' + DIM + '" stroke-dasharray="2 3"/><circle cx="' + (W - 6) + '" cy="' + y(now).toFixed(1) + '" r="4.5" fill="' + dot + '"/>') + '</svg>';
  }
  function fiveDays(rows) {
    var got = rows.filter(function (r) { return Array.isArray(r.value_days) && r.value_days.length > 1; });
    if (!got.length) return '';
    return '<section class="r2-card r2-five">' + hd('VALUE, LAST FIVE DAYS', '') + '<span class="r2-fivec" style="grid-template-columns:repeat(' + got.length + ',minmax(0,1fr))">' + got.map(function (r) {
      return '<span class="' + asleep(r).trim() + '">' + fiveSvg(r.value_days.slice(-5), num(r.now), 96, 50, tone(r, WHITE)) + '<span class="r2-hr">' + esc(r.symbol) + '</span></span>';
    }).join('') + '</span></section>';
  }

  var HOUR_TONE = { 'BROKE UP': LIME, 'BROKE DOWN': RED, 'BOTH': TEAL, 'INSIDE': WHITE, 'FORMING': GREY };
  function levelsHtml(d) {
    var rows = rowsOf(d).slice(0, 3);
    if (!rows.length) return '';
    var f = function (v) { v = num(v); return v == null ? '\u2014' : v.toFixed(2); };
    return rows.map(function (r) {
      var word = stateRight(r) || (VALUE_WORDS[r.word] ? '<span style="color:' + VALUE_WORDS[r.word] + '">' + r.word + '</span>' : '');
      if (r.state === 'no_reading') return '<section class="r2-card r2-lv">' + hd(esc(r.symbol), word) + '</section>';
      var used = num(r.range_used_pct), vol = num(r.volume_x), fh = HOUR_TONE[r.first_hour] ? r.first_hour : null;
      return '<section class="r2-card r2-lv' + asleep(r) + '">' + hd(esc(r.symbol) + ' <span style="color:' + (late(r) ? GREY : WHITE) + ';font-size:13px;letter-spacing:0">' + f(r.now) + '</span>', word, 'font-size:12px;font-weight:600') + rangeMap(r)
        + '<span class="r2-lvl">'
        + (used != null ? '<span>range <b style="color:' + tone(r, used >= 80 ? TEAL : WHITE) + '">' + Math.round(used) + '%</b></span>' : '')
        + (vol != null ? '<span>volume <b style="color:' + tone(r, vol >= 1.3 || vol <= 0.7 ? TEAL : WHITE) + '">' + vol.toFixed(1) + '\u00d7</b></span>' : '')
        + (fh ? '<span>first hour <b style="color:' + tone(r, HOUR_TONE[fh]) + '">' + fh + '</b></span>' : '') + '</span>'
        + '<span class="r2-lvg">' + [['LOW', r.y_low], ['VALUE', r.val], ['TO', r.vah], ['HIGH', r.y_high]].map(function (x) {
          return '<span><span class="r2-hr">' + x[0] + '</span><span class="m" style="font-size:13px">' + f(x[1]) + '</span></span>';
        }).join('') + '</span></section>';
    }).join('') + fiveDays(rows) + '<span class="r2-legend"><span class="r2-leg"><i style="width:14px;height:3px;background:' + NAVY + ';border-radius:0"></i>last session</span>'
      + '<span class="r2-leg"><i style="width:14px;height:9px;background:' + TEAL + '4d"></i>value</span>'
      + '<span class="r2-leg"><i style="width:14px;height:4px;box-sizing:border-box;border:1px solid ' + GREY + ';border-top:0;border-radius:0"></i>overnight</span></span>';
  }

  /* R-IV.1661: a session that is over costs nothing any more, so its bar goes at the close (the stored
     prices are the evening before's and still hold it). From 4 PM in New York the date eight hours on is
     tomorrow's; a half day closes at 1 PM and says after_hours from then, so eleven hours there. */
  function ahead(d) {
    var from = etDate((ms(d.built_at) || Date.now()) + (d.session === 'after_hours' ? 11 : 8) * 36e5);
    return d.days.filter(has).filter(function (x) { return String(x.joint_to || x.date).slice(0, 10) >= from; });
  }
  function nextHtml(d) {
    var out = '';
    if (Array.isArray(d.days)) {
      var days = ahead(d).slice(0, 10);
      var cols = days.reduce(function (n, x) { return n + (x.joint_to ? 2 : 1); }, 0) || 1;
      var mx = Math.max.apply(null, days.map(function (x) { return num(x.size_pct) || 0; }).concat([0.1]));
      out += '<section class="r2-card">' + hd('WHAT EACH DAY COSTS', 'SPY \u00b1%')
        + '<span class="r2-days" role="img" aria-label="the coming sessions" style="grid-template-columns:repeat(' + cols + ',minmax(0,1fr))">' + days.map(function (x) {
          var v = num(x.size_pct);
          var col = x.notable ? TEAL : x.event ? '#3b4a78' : '#26365a';
          /* R-IV.1641(c)3: a session with no expiry of its own shares ONE bar with the next
             (joint_to): two columns wide, the joint figure, both dates under it. Never split. */
          var j = x.joint_to;
          return '<span class="r2-day"' + (j ? ' style="grid-column:span 2"' : '') + '><span class="m" style="font-size:11px;color:' + (x.notable ? TEAL : WHITE) + '">' + (v == null ? '\u2014' : v.toFixed(1)) + '</span>'
            + '<span class="r2-dbar" style="height:' + (v == null ? 2 : Math.max(3, v / mx * 116)).toFixed(0) + 'px;background:' + col + '"></span>'
            + '<span class="r2-hr">' + wd(x.date) + (j ? '\u2013' + wd(j) : '') + '</span><span class="r2-hr">' + dayNum(x.date) + (j ? '\u2013' + dayNum(j) : '') + '</span></span>';
        }).join('') + '</span></section>';
    }
    if (Array.isArray(d.dates)) {
      out += '<section class="r2-card r2-list">' + hd('DATES', '') + '<div>' + d.dates.filter(has).slice(0, 5).map(function (x) {
        var v = num(x.size_pct);
        var tone = x.kind === 'closed' ? GREY : x.notable ? TEAL : WHITE;
        return '<div class="r2-drow"><span class="m r2-dd">' + wd(x.date) + ' ' + dayNum(x.date) + '</span><span class="r2-dt" style="color:' + tone + '">' + dateWords(x) + '</span>'
          + '<span class="m r2-dv">' + (v == null ? '' : '\u00b1' + v.toFixed(1) + '%') + '</span></div>';
      }).join('') + '</div></section>';
    }
    return out + reportsHtml(d.reports);
  }
  /* R-IV.1674: who reports. The band is the move the options charge for, the two ticks the usual move after the
     last four reports; teal where the first is a quarter above the second, or a fifth below it. */
  function reportBar(p, u, top, dear) {
    return '<span class="r2-rbar">' + abs('left:0;right:0;top:9px;height:1px;background:' + LINE) + abs('left:50%;top:5px;width:1px;height:9px;background:' + LINE)
      + (p == null ? '' : abs('left:' + (50 - p / top * 48).toFixed(1) + '%;width:' + (p / top * 96).toFixed(1) + '%;top:5px;height:9px;border-radius:2px;background:' + TEAL + (dear ? '99' : '59')))
      + (u == null ? '' : abs('left:' + (50 - u / top * 48).toFixed(1) + '%;top:3px;width:1px;height:13px;background:' + GREY) + abs('left:' + (50 + u / top * 48).toFixed(1) + '%;top:3px;width:1px;height:13px;background:' + GREY)) + '</span>';
  }
  function reportsHtml(o) {
    var rows = rowsOf(o).slice(0, 6);
    if (!rows.length) return '';
    var top = Math.max.apply(null, rows.map(function (r) { return Math.max(num(r.priced_pct) || 0, num(r.usual_pct) || 0); }).concat([1]));
    var leg = '<span class="r2-leg" style="gap:10px"><span class="r2-leg"><i style="width:12px;height:9px;background:' + TEAL + '59"></i>priced</span><span class="r2-leg"><i style="width:1px;height:11px;border-radius:0;background:' + GREY + '"></i>usual</span></span>';
    return '<section class="r2-card r2-list">' + hd('REPORTS', leg) + '<div>' + rows.map(function (r) {
      var p = num(r.priced_pct), u = num(r.usual_pct), dear = p != null && u != null && (p >= u * 1.25 || p <= u * 0.8);
      return '<div class="r2-drow"><span class="m r2-dd">' + wd(r.date) + ' ' + dayNum(r.date) + '</span><span class="m r2-rsym">' + esc(r.symbol) + '<span class="r2-hr">' + (r.when === 'AM' ? 'before' : r.when === 'PM' ? 'after' : '') + '</span></span>'
        + reportBar(p, u, top, dear) + '<span class="m r2-dv r2-rv" style="color:' + (dear ? TEAL : WHITE) + '">' + (p == null ? '\u2014' : '\u00b1' + p.toFixed(1) + '%') + '</span></div>';
    }).join('') + '</div></section>';
  }

  var PAINT = { futures: futuresHtml, flow: flowHtml, sectors: sectorsHtml, rates: ratesHtml, vol: volHtml, levels: levelsHtml, next: nextHtml };

  /* ── The ? key ─────────────────────────────────────────────────────────────────────────── */
  function keyPic(kind) {
    switch (kind) {
      case 'dial': return dial(70);
      case 'ribbon': {
        var rb = [];
        for (var i = 0; i < 40; i++) rb.push(i % 13 < 5 ? 'breakdown' : i % 13 < 8 ? 'uptrend' : 'range_chop');
        return ribbon(rb, 2);
      }
      case 'crowd': return crowdBar(92, 55);
      case 'premium': return premiumBar(30, TEAL);
      case 'squares': return squares({ 20: { above: true }, 50: { above: true, changed: true }, 200: { above: false } });
      case 'usual': return usualBar(0.6, LIME);
      case 'flow': return centreBar(0.25, LIME);
      case 'breadth': return '<span class="r2-fbs">' + [[64, LIME], [48, TEAL], [30, RED]].map(function (x) {
        return '<span class="r2-fb"><i style="width:' + x[0] + '%;background:' + x[1] + '"></i></span>'; }).join('') + '</span>';
      case 'night': return nightBar({ y_low: 10, y_high: 20, night_low: 16, night_high: 19, close: 17, last: 18.5 });
      case 'spark': return '<svg aria-hidden="true" width="88" height="18" viewBox="0 0 88 18" fill="none" stroke="' + GREY + '" stroke-width="1.4"><polyline points="' + poly([3, 5, 4, 7, 6, 9, 8, 11, 10, 12], 88, 18, 1) + '"/></svg>';
      case 'tide': return '<svg aria-hidden="true" width="88" height="24" viewBox="0 0 88 24" fill="none" stroke-width="2"><line x1="0" x2="88" y1="12" y2="12" stroke="' + DIM + '" stroke-width="1" stroke-dasharray="3 4"/><polyline stroke="' + LIME + '" points="0,12 30,9 60,6 88,3"/><polyline stroke="' + RED + '" points="0,12 30,13 60,15 88,17"/></svg>';
      case 'movers': return '<span class="r2-mbar" style="display:block"><i style="width:70%;background:' + LIME + '"></i></span>';
      case 'prints': return '<span class="m" style="font-size:11px;color:' + TEAL + '">OPENED</span>';
      case 'cells': return '<span class="r2-cells r2-c3"><span style="background:' + cellBg(1) + '">&nbsp;</span><span style="background:' + cellBg(0.6) + ';border-color:' + WHITE + '">&nbsp;</span><span style="background:' + cellBg(-0.5) + '">&nbsp;</span></span>';
      case 'leads': return '<span style="display:flex;gap:10px">' + arrow(1) + arrow(-1) + arrow(0) + '</span>';
      case 'curve': return '<svg aria-hidden="true" width="88" height="24" viewBox="0 0 88 24" fill="none" stroke-width="2"><polyline stroke="' + DIM + '" stroke-dasharray="4 4" points="2,20 30,15 58,13 86,6"/><polyline stroke="' + TEAL + '" points="2,22 30,13 58,12 86,4"/></svg>';
      case 'priced': return '<span class="r2-prt" style="display:block;width:88px">' + abs('left:0;right:0;top:4px;height:4px;border-radius:2px;background:' + TRACK2)
        + abs('left:25%;width:35%;top:4px;height:4px;background:' + TEAL + '66') + abs('left:calc(60% - 6px);top:0;width:12px;height:12px;box-sizing:border-box;border-radius:50%;background:' + CARD + ';border:2px solid ' + GREY)
        + abs('left:calc(25% - 6px);top:0;width:12px;height:12px;border-radius:50%;background:' + TEAL) + '</span>';
      case 'vixcurve': return '<svg aria-hidden="true" width="88" height="24" viewBox="0 0 88 24" fill="none"><polyline stroke="' + GREY + '" stroke-width="2" points="4,18 32,14 60,9 84,6"/></svg>';
      case 'map': return rangeMap({ y_low: 10, y_high: 20, val: 12, vah: 17, poc: 14, close: 15, now: 18, on_low: 15, on_high: 18.5 });
      case 'used': return '<span class="m" style="font-size:12px;color:' + TEAL + '">80%</span>';
      case 'hour': return '<span class="m" style="font-size:11px;color:' + LIME + '">BROKE UP</span>';
      case 'busy': return '<span class="m" style="font-size:12px;color:' + TEAL + '">1.4\u00d7</span>';
      case 'five': return fiveSvg([[10, 14], [12, 17], [16, 21], [15, 20], [19, 24]].map(function (v) { return { val: v[0], vah: v[1] }; }), 23, 88, 30, WHITE);
      case 'report': return reportBar(6, 4, 7);
      case 'days': return '<span style="display:flex;gap:4px;align-items:flex-end;height:24px">' + [8, 14, 12, 22, 10].map(function (h, i) {
        return '<span style="width:12px;height:' + h + 'px;border-radius:2px;background:' + (i === 3 ? TEAL : '#26365a') + '"></span>'; }).join('') + '</span>';
    }
    return '';
  }
  function keyHtml(screen) {
    var k = KEY[screen], present = live.present[screen];
    var rows = k.rows.filter(function (r) {
      if (!r.card || !present) return true;
      return r.card.split('|').some(function (c) { return present[c]; });
    });
    return '<section class="r2-card r2-key-card">' + hd(k.title, '') + '<div>' + rows.map(function (r) {
      return '<div class="r2-krow"><span class="r2-kpic">' + keyPic(r.pic) + '</span><span class="r2-ktext">' + esc(r.text) + '</span></div>';
    }).join('') + '</div></section>'
      + '<section class="r2-card">' + hd('COLOURS', '') + '<span class="r2-kcols">' + COLOURS.map(function (c) {
        return '<span><i style="background:' + c[0] + '"></i>' + c[1] + '</span>';
      }).join('') + '</span></section>'
      /* R-IV.1641(b)3: the classic page opens from here too. Beside CLOSE, so the sheet is no taller. */
      + '<div class="r2-foot"><a class="r2-classic m" href="/app?phone=classic">CLASSIC</a>'
      + '<button type="button" class="r2-close m" data-r2-close>CLOSE</button></div>'
      + '<span class="r2-ver m">' + versionLine() + '</span>';
  }

  /* ── State, reads and painting ─────────────────────────────────────────────────────────── */
  var live = { home: null, screens: {}, at: {}, present: {} };
  var HOME_MS = 15000, SCREEN_MS = 60000;
  var root, track, keyBox, index = 0, width = 0, frame = 0, madeInert = [];

  function getJson(u) {
    var f = window.__v2 && window.__v2.apiFetch;
    /* R-IV.1652: the page's head asked for Home's first answer before this script had arrived. It is
       used once, and not at all when the page sat in the background and the answer is old by now. */
    var first = null;
    if (u === '/api/phone/home' && window.pv2FirstHome) {
      if (Date.now() - window.pv2FirstHomeAt < HOME_MS) first = window.pv2FirstHome;
      window.pv2FirstHome = null;
    }
    return (first || (f ? f(u) : fetch(u, { credentials: 'same-origin', cache: 'no-store' }))).then(function (r) {
      if (!r.ok) { var e = new Error('HTTP ' + r.status); e.status = r.status; throw e; }
      return r.json();
    });
  }
  function screenEl(n) { return track.querySelector('[data-r2-n="' + n + '"]'); }

  /* (d)6: a call word too long for one line drops to 17 px, then wraps onto two at 15 px. */
  function fitWords(el) {
    el.querySelectorAll('.r2-word').forEach(function (w) {
      w.style.fontSize = '20px'; w.style.whiteSpace = 'nowrap'; w.style.lineHeight = '';
      if (w.scrollWidth > w.clientWidth + 1) w.style.fontSize = '17px';
      if (w.scrollWidth > w.clientWidth + 1) { w.style.fontSize = '15px'; w.style.whiteSpace = 'normal'; w.style.lineHeight = '1.05'; }
    });
  }
  function paintHome() {
    var el = screenEl(0);
    el.innerHTML = homeHtml(live.home);
    fitWords(el);
    /* Two dates that do not both fit are one, the nearer: never a cut word (two reports can share a
       day, "Jobs report, Retail sales"). */
    var strip = el.querySelector('.r2-strip');
    if (strip && strip.children.length > 1 && [].some.call(strip.children, function (x) { return x.scrollWidth > x.clientWidth + 1; })) strip.removeChild(strip.lastChild);
    paintHeader();
  }
  function paintScreen(n) {
    var name = SCREENS[n], d = live.screens[name];
    var body = has(d) && d.state === 'ok' ? PAINT[name](d) : emptyScreen(name);
    var present = {};
    if (has(d)) Object.keys(d).forEach(function (k) { if (has(d[k]) || Array.isArray(d[k])) present[k] = true; });
    if (name === 'levels') rowsOf(d).forEach(function (r) {
      if (num(r.volume_x) != null) present.volume = true;
      if (Array.isArray(r.value_days) && r.value_days.length > 1) present.five = true;
    });
    live.present[name] = present;
    screenEl(n).innerHTML = body;
  }

  var PILL_WORD = { regular: 'OPEN', pre_market: 'PRE-MARKET', after_hours: 'OVERNIGHT', overnight: 'OVERNIGHT', closed: 'CLOSED' };
  function halfDay(home) {
    if (typeof home.half_day === 'boolean') return home.half_day;
    var td = (home.next || {}).today;
    return okish(td) && !!td.words && !/holiday/i.test(td.words);
  }
  function indexAsOf(home) {
    if ((home.header || {}).index_as_of) return ms(home.header.index_as_of);
    var by = tileMap(home), best = null;
    ['spx', 'ndx', 'rut'].forEach(function (k) {
      var t = by[k], v = t && ms(t.as_of);
      if (v != null && (best == null || v > best)) best = v;
    });
    return best;
  }
  function ageWords(s) { return s < 60 ? Math.round(s) + 's' : s < 3600 ? Math.round(s / 60) + ' min' : Math.round(s / 3600) + ' h'; }
  /* (b)2: BREAKER needs the room, so the name becomes its first letter: still 44 px, still Home. */
  function setBrand(top, armed) {
    var el = top.querySelector('.r2-brand');
    el.textContent = armed ? 'P' : 'PANDORA';
    el.style.minWidth = armed ? '44px' : '';
  }
  function paintHeader() { headerInto(root, live.home); }
  /* R-IV.1664: the wide page has the same pill, breaker, dot and age, and room for the whole name. */
  function headerInto(top, home, wide) {
    var pill = top.querySelector('.r2-pill-s'), brk = top.querySelector('.r2-breaker');
    var dot = top.querySelector('.r2-dot'), age = top.querySelector('.r2-agew');
    if (!has(home) || home.state !== 'ok') { pill.hidden = true; brk.hidden = true; setBrand(top, false); age.textContent = ''; dot.style.background = AMBER; return; }
    var regular = inSession(home);
    var word = PILL_WORD[home.session] || '';
    if (regular && halfDay(home)) word = 'HALF DAY';
    pill.hidden = !word;
    pill.textContent = word;
    var pc = regular ? LIME : home.session === 'closed' ? GREY : TEAL;
    pill.style.color = pc; pill.style.borderColor = pc + '66';
    var ks = home.kill_switch;
    /* (e): the BREAKER pill must never be hidden while the kill switch is armed. */
    brk.hidden = !(has(ks) && (ks.active === true || (ks.display_state && !/^CLEAR/i.test(ks.display_state))));
    setBrand(top, !brk.hidden && !wide);
    /* R-IV.1661: a closed market is not late. While the three index tiles are closed the dot is grey and
       the time beside it is the hub's own, how long ago this answer was made; amber still means that
       the hub has gone quiet. */
    var by = tileMap(home);
    var resting = !regular && (home.session === 'closed' || ['spx', 'ndx', 'rut'].every(function (k) { return shut(by[k]); }));
    var t = resting ? ms(home.built_at) : indexAsOf(home);
    if (t == null) { age.textContent = ''; dot.style.background = AMBER; return; }
    var s = Math.max(0, (Date.now() - t) / 1000);
    age.textContent = ageWords(s);
    dot.style.background = s > (regular ? 180 : 1200) ? AMBER : resting ? GREY : LIME;
  }

  /* R-IV.1652: the desktop's stylesheets (BOOK and the sign-in window use them) wait for Home's first
     answer, good or bad, and apply once the screen has been drawn. */
  function deskStyles() {
    if (!window.pv2DeskStyles) return;
    requestAnimationFrame(function () { setTimeout(function () { whenStill('desk', window.pv2DeskStyles); }, 0); });
  }
  function readHome() {
    if (document.hidden || !document.documentElement.classList.contains('r2-on')) return;
    if (inBook()) paintHeader();
    /* (b)3: "warming" or an error keeps the last good answer on the screen; its age keeps counting. */
    getJson('/api/phone/home').then(function (d) {
      deskStyles();
      setTimeout(function () { whenStill('book', loadBook); }, 400);
      if (!has(d) || d.state !== 'ok') { paintHeader(); return; }
      live.home = d;
      whenStill('home', function () {
        paintHome();
        if (index === 3 || index === 4) paintScreen(index);      // both compare dates with last_session
      });
      setTimeout(readAhead, 700);
    }, function () { deskStyles(); paintHeader(); });
  }
  function readScreen(n, force) {
    var name = SCREENS[n];
    if (!name || n === 0 || document.hidden || Date.now() - (asking[name] || 0) < SCREEN_MS - 2000) return Promise.resolve();
    var at = live.at[name] || 0;
    if (!force && Date.now() - at < SCREEN_MS - 2000) return Promise.resolve();
    live.at[name] = asking[name] = Date.now();                 // a time, not a yes: an answer that never comes is asked for again
    var draw = function () { asking[name] = 0; whenStill(name, function () { paintScreen(n); }); };
    return getJson('/api/phone/screen/' + name).then(function (d) {
      if (has(d) && d.state === 'ok') { live.screens[name] = d; draw(); }
      else if (!live.screens[name]) draw();
      else asking[name] = 0;
    }, function () { if (!live.screens[name]) draw(); else asking[name] = 0; });
  }
  /* R-IV.1673(a): once Home stands, each screen is asked for once, one after the other, so a swipe finds it
     drawn and not a set of empty boxes. The hub answers these from memory. */
  var asking = {}, asksAhead = false;
  function readAhead() {
    if (asksAhead || document.hidden || !live.home) return;
    var n = SCREENS.findIndex(function (name, i) { return i > 0 && !live.at[name]; });
    if (n < 0) return;
    asksAhead = true;
    readScreen(n, false).then(function () { asksAhead = false; setTimeout(readAhead, 120); });
  }

  /* ── Shell and behaviour ───────────────────────────────────────────────────────────────── */
  function shell() {
    var screens = SCREENS.map(function (name, i) {
      return '<section class="r2-screen" data-r2-n="' + i + '" aria-label="' + (i ? PILLS[i] : 'HOME') + '">' + (i ? emptyScreen(name) : emptyHome()) + '</section>';
    });
    return '<header class="r2-top">'
      + '<button type="button" class="r2-brand" data-r2-go="0" aria-label="PANDORA">PANDORA</button><span class="r2-grow"></span>'
      + '<span class="r2-pill-s m" hidden></span><span class="r2-breaker m" hidden>BREAKER</span>'
      + '<span class="r2-age"><i class="r2-dot"></i><span class="r2-agew m"></span></span>'
      + '<button type="button" class="r2-q" data-r2-key aria-label="?"><span class="m">?</span></button>'
      + '</header>'
      /* Home has no buttons. The row begins at MARKETS and stays put from there on (position: sticky), so the
         browser itself brings it in from Home, together with the screen. */
      + '<div class="r2-main"><div class="r2-track">' + screens[0] + '<div class="r2-rest"><div class="r2-bar">' + pillsHtml() + '</div>' + screens.slice(1).join('') + '</div></div>'
      + '<span class="r2-dots" role="img">' + times(8, '<i></i>') + '</span><div class="r2-keybox" hidden></div></div>'
      + '<nav class="r2-nav" aria-label="AGORA STATER ABACUS BOOK">'
      + '<a class="r2-deck m" href="/app" aria-current="page">AGORA</a>'
      + '<a class="r2-deck m" href="/app/stater">STATER</a>'
      + '<a class="r2-deck m" href="/app/analytics">ABACUS</a>'
      + '<button type="button" class="r2-book m" data-r2-book><svg aria-hidden="true" width="13" height="13" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2 3h10M2 7h10M2 11h6"/></svg>BOOK</button>'
      + '</nav>';
  }
  function mark(i) {
    var was = index;
    index = clamp(i, 0, 7);
    if (index !== was) { closeKey(); say(); readScreen(index, !live.screens[SCREENS[index]]); }
  }
  /* Which button and which dot are on, for a screen reader; the light itself is drawn by glide(). */
  function say() {
    buttons.forEach(function (b, i) { if (i + 1 === index) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current'); });
    dotRow.setAttribute('aria-label', (index + 1) + ' of 8');
  }
  function go(i, smooth) {
    var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    closeKey();
    /* The screens it passes on the way are not read: only the one that was tapped. */
    tapped = Math.abs(track.scrollLeft / size.page - i) > 0.01 ? i : null;
    if (tapped != null) { touchedAt = Date.now(); busy(); }
    track.scrollTo({ left: i * size.page, behavior: smooth && !calm ? 'smooth' : 'auto' });
    mark(i);
  }

  /* ── The light on the row (R-IV.1673(a)) ── p is where the screens stand, 0 to 7, and in between while a
     finger moves them. The light, the dots and the row's own scroll are three drawings of that one number. */
  var bar, row, lit, dotRow, buttons = [], spots = [], seen = 0, leg = null, tapped = null, moving = false, rest = 0, later = {}, size = null;
  function measure() {
    if (!row.clientWidth) return;
    var l = lit.getBoundingClientRect();
    spots = buttons.map(function (b) { var r = b.getBoundingClientRect(); return { x: r.left - l.left, w: r.width }; });
    size = { page: track.getBoundingClientRect().width, row: row.clientWidth, all: row.scrollWidth, lit: l.width };
    leg = null;
  }
  function spot(p) {
    var q = clamp(p, 1, 7) - 1, i = Math.min(5, Math.floor(q)), f = q - i, a = spots[i], b = spots[i + 1];
    return { x: a.x + (b.x - a.x) * f, w: a.w + (b.w - a.w) * f };
  }
  function centred(p) { var o = spot(p); return clamp(o.x + o.w / 2 - size.row / 2, 0, size.all - size.row); }
  function glide(p) {
    if (!size) return;
    p = clamp(p, 0, 7);
    var o = spot(p);
    lit.style.setProperty('--l', o.x.toFixed(2) + 'px');
    lit.style.setProperty('--r', (size.lit - o.x - o.w).toFixed(2) + 'px');
    [].forEach.call(dotRow.children, function (d, i) { d.style.setProperty('--on', Math.max(0, 1 - Math.abs(p - i)).toFixed(3)); });
    /* The row starts from wherever a thumb left it, and has the next button in its middle when the screen is there. */
    if (p === seen) return;
    var to = tapped != null ? tapped : Math.abs(p - seen) >= 1 ? p : p > seen ? Math.floor(seen + 0.001) + 1 : Math.ceil(seen - 0.001) - 1;
    if (!leg || leg.to !== to) leg = { from: seen, to: to, s: row.scrollLeft };
    row.scrollLeft = leg.s + (centred(leg.to) - leg.s) * (leg.to === leg.from ? 1 : clamp((p - leg.from) / (leg.to - leg.from), 0, 1));
    seen = p;
  }
  /* NOTHING IS DRAWN INTO A SCREEN WHILE THE SCREENS MOVE OR A FINGER IS ON THEM. When what is inside them changes,
     the browser puts the last screen back in place at once, and the swipe jumps back under the finger. So an answer
     that comes in the middle waits until they rest: 0.14 s after the last movement, with one screen exactly in its
     place, a tapped one reached and no finger down. (Four seconds without any movement count as rest too: a lifted
     finger is not always reported.) */
  var finger = 0, touchedAt = 0;
  function whenStill(key, draw) { if (moving) later[key] = draw; else draw(); }
  function busy() { moving = true; clearTimeout(rest); rest = setTimeout(settled, 140); }
  function touched(e) { finger = e.touches.length; touchedAt = Date.now(); busy(); }
  function settled() {
    clearTimeout(rest);
    var p = size ? track.scrollLeft / size.page : 0;
    if ((finger || Math.abs(p - (tapped != null ? tapped : Math.round(p))) > 0.01) && Date.now() - touchedAt < 4000) { rest = setTimeout(settled, 140); return; }
    moving = false; tapped = null;
    var all = later; later = {};
    Object.keys(all).forEach(function (k) { all[k](); });
    measure();
    readAhead();
  }
  function moved() {
    touchedAt = Date.now(); busy();
    if (frame) return;
    frame = requestAnimationFrame(function () {
      frame = 0;
      if (!track.clientWidth || !size) return;
      var p = track.scrollLeft / size.page, near = Math.round(p);
      glide(Math.abs(p - near) < 0.004 ? near : p);
      if (tapped == null) mark(near);
    });
  }
  function realign() {
    if (track.clientWidth && track.clientWidth !== width) {
      width = track.clientWidth;
      measure();
      seen = index; tapped = null;
      track.scrollTo({ left: index * size.page, behavior: 'auto' });
      row.scrollLeft = centred(index);
      glide(index);
    }
  }
  function openKey() {
    keyBox.innerHTML = inBook() ? window.r2Book.key() : keyHtml(SCREENS[index]);
    keyBox.hidden = false;
    track.setAttribute('inert', '');
  }
  function closeKey() {
    if (!keyBox || keyBox.hidden) return;
    keyBox.hidden = true; keyBox.innerHTML = '';
    if (!inBook()) track.removeAttribute('inert');
  }

  /* R-IV.1662: BOOK in this look is a file of its own, fetched when Home has been drawn, so it costs the
     opening nothing. Until it is here, or when it cannot be fetched, BOOK is the older panel, as before. */
  function inBook() { return !!window.r2Book && window.r2Book.isOpen(); }
  /* BOOK's files come after Home's first picture. A thumb that is quicker than they are is remembered, and the
     button dims: BOOK opens when they are here. The page's older panel (on this address) opens when they cannot
     come, after five seconds of waiting, and at a second tap. */
  var wanted = 0;
  function want(id) { clearTimeout(wanted); wanted = id; root.querySelector('[data-r2-book]').style.opacity = id ? '.5' : ''; }
  function openBook() {
    if (window.r2Book) window.r2Book.open();
    else if (window.r2BookFiles && !wanted) { want(setTimeout(openBook, 5000)); loadBook(); }
    else { want(0); location.hash = '#positions'; }
  }
  function bookCame() {
    if (!window.r2Book) window.r2BookFiles = null;
    if (wanted) { want(0); openBook(); }
  }
  function loadBook() { fetchBook({ root: function () { return root; }, track: function () { return track; }, closeKey: closeKey }); }
  function fetchBook(kit) {
    var files = window.r2BookFiles;
    if (!files || window.r2kit) return;
    window.r2kit = Object.assign(kit, { getJson: getJson, esc: esc, num: num, has: has, clamp: clamp, signed: signed, lateTime: lateTime, hd: hd, usualBar: usualBar,
      colours: { LIME: LIME, RED: RED, TEAL: TEAL, AMBER: AMBER, WHITE: WHITE, GREY: GREY, DIM: DIM, CARD: CARD, TRACK2: TRACK2 } });
    var l = document.createElement('link'), s = document.createElement('script');
    l.rel = 'stylesheet'; l.href = files[1]; document.head.appendChild(l);
    s.onload = s.onerror = bookCame;
    s.src = files[0]; document.head.appendChild(s);
  }

  function build() {
    root = document.createElement('div');
    root.id = 'r2';
    root.innerHTML = shell();
    document.body.appendChild(root);
    track = root.querySelector('.r2-track');
    keyBox = root.querySelector('.r2-keybox');
    bar = root.querySelector('.r2-bar'); row = root.querySelector('.r2-pills'); lit = root.querySelector('.r2-lit'); dotRow = root.querySelector('.r2-dots');
    buttons = [].slice.call(row.querySelectorAll('button'));
    say();

    track.addEventListener('scroll', function (e) { if (e.target === track) moved(); }, { passive: true });
    track.addEventListener('scrollend', function (e) { if (e.target === track) settled(); });
    ['touchstart', 'touchend', 'touchcancel'].forEach(function (k) { track.addEventListener(k, touched, { passive: true }); });
    /* A finger put down on the screens takes over from a tapped button's glide. */
    track.addEventListener('pointerdown', function (e) { if (!bar.contains(e.target)) tapped = null; }, { passive: true });

    root.addEventListener('click', function (e) {
      /* From BOOK, the name and AGORA lead back to the screens without loading the page again. */
      if (inBook() && e.target.closest('.r2-brand, .r2-deck[aria-current="page"]')) { e.preventDefault(); closeKey(); window.r2Book.close(); return; }
      var el = e.target.closest('[data-r2-go], [data-r2-book], [data-r2-key], [data-r2-close]');
      if (!el) return;
      if (el.hasAttribute('data-r2-key')) { if (keyBox.hidden) openKey(); else closeKey(); }
      else if (el.hasAttribute('data-r2-close')) closeKey();
      else if (el.hasAttribute('data-r2-go')) go(Number(el.getAttribute('data-r2-go')), true);
      else { closeKey(); openBook(); }
    });

    window.addEventListener('resize', function () {
      if (document.documentElement.classList.contains('r2-on')) realign();
    });
    /* Back from the older panel the screens are put in their place again. Only then: other words come and go in
       this class too (the head's own, eight seconds after opening), and in a swipe this would pull the screen back. */
    var covered = false;
    new MutationObserver(function () {
      var now = document.documentElement.classList.contains('pp-open');
      if (covered && !now) { width = 0; realign(); }
      covered = now;
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

    /* The four words are fitted by width, so they are fitted again when their letters arrive. */
    if (document.fonts && document.fonts.load) {
      document.fonts.load("20px 'Orbit'").then(function () { if (live.home) whenStill('fit', function () { fitWords(screenEl(0)); }); }, function () {});
    }
    setInterval(readHome, HOME_MS);
    setInterval(function () { if (index) readScreen(index, false); }, 15000);
    setInterval(function () { if (!document.hidden && live.home) paintHeader(); }, 5000);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) { readHome(); if (index) readScreen(index, false); }
    });
  }

  function sync() {
    if (NARROW.matches) {
      if (!root) build();
      document.documentElement.classList.add('r2-on');
      ['.v2-topbar', '.v2-page', '.deck-bar'].forEach(function (sel) {
        var el = document.querySelector(sel);
        if (el && !el.hasAttribute('inert')) { el.setAttribute('inert', ''); madeInert.push(el); }
      });
      width = 0;
      realign();
      readHome();
    } else {
      document.documentElement.classList.remove('r2-on');
      madeInert.forEach(function (el) { el.removeAttribute('inert'); });
      madeInert = [];
    }
  }
  if (NARROW.addEventListener) NARROW.addEventListener('change', sync);
  else NARROW.addListener(sync);
  sync();
  /* R-IV.1664: the wide page (desk-r2.js) draws these same cards from the same answers. Each function gives
     back the words of its card; nothing here is drawn twice in two ways. */
  window.r2draw = { live: live, PAINT: PAINT, empty: emptyScreen, calls: callsHtml, tile: tileHtml, tileMap: tileMap, inSession: inSession, world: worldCard,
    alarm: function (a) { return alarmBand(a) + triad(a, a.side === 'down'); }, header: headerInto, fitWords: fitWords, getJson: getJson, key: keyHtml, box: box, times: times, book: fetchBook,
    HOME_MS: HOME_MS, SCREEN_MS: SCREEN_MS };
})();

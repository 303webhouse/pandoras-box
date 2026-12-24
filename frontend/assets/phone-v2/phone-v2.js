/* Phone view (R-IV.1542 skeleton; default on phones since R-IV.1566).
 * Pin 14 (R-IV.1605(e)): no change of behaviour; the pin moves so an open pin-13 page reloads
 * through the pin check and takes the page's one-time re-fetch of the bare /app addresses.
 *
 * Loaded by the loader in v2.html at 768px or narrower, unless the Classic view was chosen.
 * It builds ONE new container on <body> and covers the page with it. It does not move,
 * re-parent or delete any tile, does not read or write the saved layout, and makes no
 * server call of its own.
 *
 * R-IV.1566(d): no invented number on a live screen. A screen that is not wired shows its
 * frame, its title and "Not wired yet", nothing else. The sample figures exist only behind
 * ?phone=mock. R-IV.1566(f): the Plan half is not drawn at all, mock or not.
 * BOOK opens the page's own Positions panel (#positions); there is no phone book screen.
 *
 * Pin 20 (R-IV.1635(f), build 32): HOME DRAWS FROM ONE READ. At once from the last good copy kept
 * on the phone (market values only, dimmed when older than 15 minutes), then from /api/phone/home,
 * then every 15 seconds while visible. The other screens start when first swiped to, or two
 * seconds after Home has drawn, never all at open. The covered desktop no longer starts at all at
 * phone width (v2.js), so this script may run before v2.js: it never needs window.__v2 for Home,
 * and the other screens wait for it.
 */
(function () {
  'use strict';

  var MOCK = new URLSearchParams(location.search).get('phone') === 'mock';
  var NARROW = window.matchMedia('(max-width: 768px)');
  var SCREENS = ['Home', 'Market', 'Flow', 'Fear and Crowd', 'Breadth and Leaders', 'Next', 'Levels', 'Backdrop'];
  var PILLS = ['MARKET', 'FLOW', 'FEAR', 'BREADTH', 'NEXT', 'LEVELS', 'BACKDROP']; // screens 1..7

  function chevron(stroke, size) {
    return '<svg aria-hidden="true" width="' + size + '" height="' + size + '" viewBox="0 0 14 14" fill="none" stroke="'
      + stroke + '" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3l4 4-4 4"/></svg>';
  }

  var NOT_WIRED = '<span class="pv2-lead pv2-notwired">Not wired yet</span>';
  var LOADING = '<span class="pv2-lead pv2-notwired">Loading</span>';

  /* ── Home: three answers ─────────────────────────────────────────────── */
  function answer(goto, label, body) {
    return '<button type="button" class="pv2-answer" data-pv2-go="' + goto + '">'
      + '<span class="pv2-row-between"><span class="pv2-label pv2-mono">' + label + '</span>' + chevron('#70829d', 14) + '</span>'
      + body + '</button>';
  }

  function nextRow(when, text, color) {
    return '<span class="pv2-next"><span class="pv2-when pv2-mono">' + when + '</span>'
      + '<span style="font-size:15px;color:' + color + '">' + text + '</span></span>';
  }

  /* R-IV.1597(b)1-2: WHICH COPY IS THIS? One line at the foot of Home: the phone pin this page is
     running and when it loaded, in plain words, so Nick can tell SPINE in one glance which copy
     he has. Beside it, Reload: a navigation to /app with a changing query value (the page's own
     pv2FreshReload), never the browser's cached copy. */
  var PHONE_PIN = (function () {
    var t = document.querySelector('script[src*="phone-v2.js?v="]');
    var m = t && /phone-v2\.js\?v=(\d+)/.exec(t.getAttribute('src'));
    return m ? m[1] : '?';
  })();
  function loadedWords(ms) {
    var d = new Date(ms || Date.now());
    var h = d.getHours(), mm = d.getMinutes();
    return ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][d.getDay()] + ' '
      + ((h % 12) || 12) + ':' + (mm < 10 ? '0' : '') + mm + ' ' + (h < 12 ? 'AM' : 'PM');
  }
  var CLASSIC_LINK = '<span class="pv2-foot">'
    + '<a class="pv2-classic" href="/app?phone=classic">Classic view</a>'
    + '<span class="pv2-ver pv2-mono">Phone view ' + PHONE_PIN + ' · loaded ' + loadedWords(window.pv2LoadedAt) + '</span>'
    + '<button type="button" class="pv2-reload pv2-mono">Reload</button>'
    + '</span>';

  function homeScreen() {
    if (!MOCK) {
      return '<div class="pv2-screen pv2-home" role="group" aria-label="Home">'
        + answer(1, 'THE MARKET', '<span class="pv2-stack" data-pv2-home="market">' + LOADING + '</span>')
        + answer(3, 'WHAT OPTIONS CHARGE', '<span class="pv2-stack" data-pv2-home="fear">' + LOADING + '</span>')
        + answer(5, 'WHAT\'S NEXT', '<span class="pv2-stack" data-pv2-home="next">' + LOADING + '</span>')
        + CLASSIC_LINK
        + '</div>';
    }
    return '<div class="pv2-screen pv2-home" role="group" aria-label="Home">'
      + answer(1, 'THE MARKET',
        '<span class="pv2-word pv2-orbit" style="color:#8b98ad">RANGE / CHOP</span>'
        + '<span class="pv2-say">Sideways for 6 sessions, leaning <span class="pv2-down">lower</span>. Only 7% of stocks are above their 50-day average.</span>'
        + '<span class="pv2-chips"><span class="pv2-chip pv2-chip-low pv2-mono">Breadth 7%</span><span class="pv2-chip pv2-chip-calm pv2-mono">Credit calm</span></span>'
        + '<span class="pv2-age pv2-mono">2 min old · 498 of 503 stocks counted</span>')
      + answer(3, 'WHAT OPTIONS CHARGE',
        '<span class="pv2-baseline"><span class="pv2-word pv2-orbit" style="color:#f5a524">RICH</span>'
        + '<span class="pv2-say">Options cost more than the market is moving.</span></span>'
        + '<span class="pv2-meter" role="img" aria-label="Options priced rich: 82 out of 100"><i></i></span>'
        + '<span class="pv2-chips"><span class="pv2-chip pv2-chip-warn pv2-mono">Fear high</span><span class="pv2-chip pv2-chip-calm pv2-mono">Bears crowded</span></span>'
        + '<span class="pv2-age pv2-mono">4 min old · crowd read from Friday\'s close</span>')
      + answer(5, 'WHAT\'S NEXT',
        nextRow('Wed', 'Sample report, 9:00 am', '#e2e8f0')
        + nextRow('Thu', 'Another sample report, 9:00 am', '#e2e8f0'))
      + CLASSIC_LINK
      + '</div>';
  }

  /* ── The seven swipe screens ───────────────────────────────────────────── */
  function pills(active) {
    var out = '<div class="pv2-pills">';
    PILLS.forEach(function (name, i) {
      var n = i + 1;
      out += '<button type="button" class="pv2-pill pv2-mono" data-pv2-go="' + n + '"'
        + (n === active ? ' aria-current="true"' : '') + '>' + name + '</button>';
    });
    return out + '</div>';
  }

  function swipeScreen(n, card) {
    return '<div class="pv2-screen" data-pv2-n="' + n + '" role="group" aria-label="' + SCREENS[n] + '">' + pills(n)
      + '<section class="pv2-card">' + card + '</section></div>';
  }

  function indexLine(ticker, change, cls, note) {
    return '<div class="pv2-line"><span class="pv2-tk pv2-mono">' + ticker + '</span>'
      + '<span class="pv2-chg pv2-mono ' + cls + '">' + change + '</span><span class="pv2-note">' + note + '</span></div>';
  }

  function mockMarketCard() {
    return '<div class="pv2-stack"><span class="pv2-label pv2-mono">THE MARKET</span>'
      + '<span class="pv2-orbit" style="font-size:38px;letter-spacing:2px;color:#8b98ad;line-height:1">RANGE / CHOP</span>'
      + '<span class="pv2-lead">Sideways for 6 sessions and leaning lower. The bounce is narrow.</span></div>'
      + '<div class="pv2-stack"><svg class="pv2-strip" role="img" aria-label="Last 22 sessions: 7 trending up, then 5 range, 5 trending down, 5 range" viewBox="0 0 318 14" preserveAspectRatio="none">'
      + '<rect x="0" y="0" width="98" height="14" fill="#7CFF6B" opacity="0.85"/><rect x="102" y="0" width="68" height="14" fill="#8b98ad" opacity="0.85"/>'
      + '<rect x="174" y="0" width="68" height="14" fill="#ff5c33" opacity="0.85"/><rect x="246" y="0" width="72" height="14" fill="#8b98ad" opacity="0.85"/></svg>'
      + '<span class="pv2-ends"><span>22 sessions ago</span><span>today</span></span></div>'
      + '<div class="pv2-rows">'
      + indexLine('SPY', '+0.6%', 'pv2-up', '0.9% under its 200-day line')
      + indexLine('QQQ', '+1.1%', 'pv2-up', '2.4% under its 200-day line')
      + indexLine('IWM', '−0.3%', 'pv2-down', '4.0% under its 200-day line')
      + '</div>'
      + '<div class="pv2-stack8"><span class="pv2-split"><span class="pv2-q">Stocks above their 50-day average</span><span class="pv2-mono pv2-down" style="font-size:20px">7%</span></span>'
      + '<span class="pv2-bar" role="img" aria-label="7 percent, in the low zone below 20 percent"><i></i><b></b></span>'
      + '<span class="pv2-small">The mark is 20%, a sample line.</span></div>'
      + '<div class="pv2-split"><span class="pv2-q">Sectors beating SPY this month</span><span class="pv2-mono" style="font-size:16px">2 of 11</span></div>'
      + '<span class="pv2-grow"></span>'
      + '<span class="pv2-age pv2-mono">Sample figures · ?phone=mock only</span>';
  }

  /* Not wired (R-IV.1566(d)): the frame, the title and "Not wired yet". No figures, no rows. */
  function notWiredCard(n) {
    return '<div class="pv2-stack"><span class="pv2-label pv2-mono">' + SCREENS[n].toUpperCase() + '</span>'
      + NOT_WIRED + '</div>'
      + '<span class="pv2-grow"></span>';
  }

  function shell() {
    var dots = '';
    SCREENS.forEach(function () { dots += '<i></i>'; });
    return '<div class="pv2-top"><span class="pv2-brand pv2-orbit">PANDORA</span><span class="pv2-grow"></span>'
      + (MOCK ? '<span class="pv2-stamp pv2-mono">MOCK</span><span class="pv2-sample pv2-mono">SAMPLE DATA</span>' : '')
      + '</div>'
      + '<div class="pv2-main">'
      + '<div class="pv2-track">'
      + homeScreen()
      + swipeScreen(1, MOCK ? mockMarketCard() : '<div class="pv2-stack"><span class="pv2-label pv2-mono">MARKET</span>' + LOADING + '</div>')
      + swipeScreen(2, MOCK ? notWiredCard(2) : '<div class="pv2-stack"><span class="pv2-label pv2-mono">FLOW</span>' + LOADING + '</div>')
      + swipeScreen(3, MOCK ? notWiredCard(3) : '<div class="pv2-stack"><span class="pv2-label pv2-mono">FEAR AND CROWD</span>' + LOADING + '</div>')
      + swipeScreen(4, MOCK ? notWiredCard(4) : '<div class="pv2-stack"><span class="pv2-label pv2-mono">BREADTH AND LEADERS</span>' + LOADING + '</div>')
      + swipeScreen(5, MOCK ? notWiredCard(5) : '<div class="pv2-stack"><span class="pv2-label pv2-mono">NEXT</span>' + LOADING + '</div>')
      + swipeScreen(6, MOCK ? notWiredCard(6) : '<div class="pv2-stack"><span class="pv2-label pv2-mono">LEVELS</span>' + LOADING + '</div>')
      + swipeScreen(7, MOCK ? notWiredCard(7) : '<div class="pv2-stack"><span class="pv2-label pv2-mono">BACKDROP</span>' + LOADING + '</div>')
      + '</div>'
      + '<div class="pv2-dots" role="img"><span class="pv2-dotrow">' + dots + '</span><span class="pv2-more">swipe for more</span></div>'
      + '</div>'
      + '<nav class="pv2-nav" aria-label="Decks and book">'
      + '<a class="pv2-deck pv2-mono" href="/app' + (MOCK ? '?phone=mock' : '') + '" aria-current="page">AGORA</a>'
      + '<a class="pv2-deck pv2-mono" href="/app/stater">STATER</a>'
      + '<a class="pv2-deck pv2-mono" href="/app/analytics">ABACUS</a>'
      + '<button type="button" class="pv2-bookbtn pv2-mono" data-pv2-book><svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2 3h10M2 7h10M2 11h6"/></svg>BOOK</button>'
      + '</nav>';
  }

  /* ── Live data (R-IV.1566(d)(e)(g)) ──────────────────────────────────────
     Only routes the desktop tiles already read, through the page's own apiFetch. A failed, empty
     or degraded read is drawn as NO DATA with the reason. A STALE read keeps its last value, dimmed,
     with its date and age (R-IV.1583(e)): never an old value as if current, and never hidden.
     Each rule below mirrors the desktop tile it names, so the two screens cannot disagree. */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  /* Naive timestamps from this backend are UTC (v2.js isoUtc). */
  function isoUtc(s) {
    if (!s) return null;
    s = String(s);
    return /[zZ]$|[+-]\d\d:?\d\d$/.test(s) ? s : s + 'Z';
  }
  function getJson(u) {
    var f = window.__v2 && window.__v2.apiFetch;
    return (f ? f(u) : fetch(u, { credentials: 'same-origin', cache: 'no-store' })).then(function (r) {
      if (!r.ok) { var e = new Error('HTTP ' + r.status); e.status = r.status; throw e; }
      return r.json();
    });
  }
  function settle(p) { return p.then(function (v) { return v; }, function () { return null; }); }
  /* Like settle, but keeps WHY a read failed: a 401 is "sign in", not "no data". */
  function settleWhy(p) {
    return p.then(function (v) { return { data: v, status: 200 }; },
      function (e) { return { data: null, status: (e && e.status) || 0 }; });
  }
  function signed(v, dp) { return (v >= 0 ? '+' : '−') + Math.abs(v).toFixed(dp); }
  function upDown(v) { return v > 0 ? 'pv2-up' : v < 0 ? 'pv2-down' : ''; }
  var ET_DAY = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', month: 'numeric', day: 'numeric' });
  function ageOf(iso) {
    var t = Date.parse(isoUtc(iso));
    if (!Number.isFinite(t)) return null;
    var m = Math.max(0, Math.round((Date.now() - t) / 60000));
    if (m < 60) return m + ' min old';
    if (m < 24 * 60) return Math.round(m / 60) + ' h old';
    return 'from ' + ET_DAY.format(new Date(t));
  }
  /* A stored session date (no clock): noon UTC is the same calendar day in New York. */
  function closeOf(day) { return day ? 'close of ' + ET_DAY.format(new Date(day + 'T12:00:00Z')) : ''; }

  /* R-IV.1601(c): THE CLOSED-MARKET WORDS. A stored day without the comma ("Thu 12/3"); the
     New York calendar day of an instant ("2026-12-04"); the next weekday after a stored day.
     The server's calendar knows holidays and this one does not: nextWeekday names Monday after a
     Friday even when Monday is a holiday (the next is Mon 2027-01-18). */
  var ET_WD = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short' });
  /* 'Wed 12/9' for a served YYYY-MM-DD trading date; '9:30 ET Mon 12/14' for a served open instant. */
  function dayWords(ymd) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ymd || ''));
    if (!m) return null;
    var wd = new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', weekday: 'short' }).format(new Date(m[0] + 'T12:00:00Z'));
    return wd + ' ' + Number(m[2]) + '/' + Number(m[3]);
  }
  function openWords(iso) {
    var t = Date.parse(iso);
    if (!Number.isFinite(t)) return null;
    var ymd = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(new Date(t));
    return '9:30 ET ' + dayWords(ymd);
  }
  var ET_YMD = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' });
  function dayWords(d) { return d ? ET_DAY.format(new Date(String(d).slice(0, 10) + 'T12:00:00Z')).replace(',', '') : ''; }
  function etDate(iso) {
    var t = Date.parse(isoUtc(iso));
    return Number.isFinite(t) ? ET_YMD.format(new Date(t)) : null;
  }
  function nextWeekday(d) {
    var t = new Date(String(d).slice(0, 10) + 'T12:00:00Z');
    do { t = new Date(t.getTime() + 864e5); } while (t.getUTCDay() === 0 || t.getUTCDay() === 6);
    return t.toISOString().slice(0, 10);
  }
  /* The REGULAR session (09:30 to 16:00 ET) is closed: the server's own session from the index
     strip; unknown is NOT closed (the desktop's rule), so a failed strip read keeps every card's
     in-session wording. R-IV.1602(c): from 12-06 21:00 ET stocks trade 23 hours a day, so the phone
     never says "market closed": stock and index cards say "Regular session closed", the options
     cards "Options closed · reopen 9:30 ET". */
  var REG_CLOSED = 'Regular session closed';
  var OPT_CLOSED = 'Options closed · reopen 9:30 ET';
  function regularClosed() {
    var s = live && live.ix && live.ix.market_session;
    return !!s && s !== 'regular';
  }
  /* The desktop's freshness bound for these reads (vintageChip freshBoundSec 900), in session only. */
  function staleInSession(p) {
    return p && p.market_session === 'regular' && Number(p.data_age_seconds) > 900;
  }

  /* R-IV.1583(e): A STALE READING IS SHOWN, NOT HIDDEN. When a feed's newest reading is late, the
     card keeps that reading, dimmed, and says its date and age in plain words in amber ("as of
     Tue, 12/1, 2 sessions old"). NO DATA is only for a read that failed, returned nothing, or a
     feed that calls its own reading untrustworthy (degraded, incoherent). A view that is stale
     carries `stale` (the words); cardOpen and ageLine draw it the same way on every card. */
  function cardOpen(v) { return '<section class="pv2-card pv2-fit' + (v.stale ? ' pv2-stale' : '') + '">'; }
  function ageLine(v, text) {
    return v.stale ? '<span class="pv2-age pv2-mono pv2-staleage">' + esc(v.stale) + '</span>'
      : '<span class="pv2-age pv2-mono">' + esc(text || '') + '</span>';
  }
  /* The age the stale decision itself used (data_age_seconds), else the payload's as_of. */
  function staleOf(p, why) {
    var a = p && p.data_age_seconds != null ? Number(p.data_age_seconds) : NaN;
    return staleWords(Number.isFinite(a) ? new Date(Date.now() - a * 1000).toISOString() : p && p.as_of, why);
  }
  function staleWords(iso, why) {
    var t = Date.parse(isoUtc(iso));
    if (!Number.isFinite(t)) return 'late, time not known' + (why ? ' · ' + why : '');
    var d = new Date(t);
    var old = Date.now() - t > 20 * 3600e3;
    return 'as of ' + (old ? ET_DAY.format(d) + ' ' + ET_HM.format(d) + ' ET' : ET_HM.format(d) + ' ET, ' + ageOf(iso))
      + (why ? ' · ' + why : '');
  }

  /* R-IV.1580(g): STATE WORDS ARE SET IN THE PLAIN FACE. The logo lettering ('Orbit') draws an
     N as a Greek letter, which Nick's screenshots caught in "NO DATA". A word that says the hub
     has no reading (NO DATA, NO READING, ...) is a state, not a name or heading, so it is never
     set in the logo face. "Not wired yet" and the failure sentences were already plain. */
  function isStateWord(w) { return /^NO\b/.test(String(w || '')); }

  function noDataCard(label, why) {
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">' + label + '</span>'
      + '<span class="pv2-word pv2-state pv2-nodata">NO DATA</span>'
      + '<span class="pv2-say">' + esc(why) + '</span></div></section>';
  }

  /* Small bars from zero, capped (the desktop Sectors vs SPY tile draws the same, SV_CAP 2.0). */
  function bars(rows, cap) {
    return '<div class="pv2-bars" role="img" aria-label="'
      + esc(rows.map(function (r) { return r.sym + ' ' + signed(r.v, 2) + '%'; }).join(', ')) + '">'
      + rows.map(function (r) {
        var w = Math.min(Math.abs(r.v), cap) / cap * 50;
        var st = r.v >= 0 ? 'left:50%;width:' + w.toFixed(2) + '%;background:#7CFF6B'
          : 'left:' + (50 - w).toFixed(2) + '%;width:' + w.toFixed(2) + '%;background:#ff5c33';
        return '<div class="pv2-bars-row"><span class="pv2-bars-sym pv2-mono">' + esc(r.sym) + '</span>'
          + '<span class="pv2-bars-track"><i style="' + st + '"></i></span></div>';
      }).join('') + '</div>';
  }

  /* The regime word: /api/stable/regime-strategy, the Strategy card's own read and colours. */
  var RS_LIME = ['uptrend', 'melt_up', 'recovery'];
  var RS_VERMILION = ['breakdown', 'bear_market', 'bear_market_rally', 'crash_liquidation'];
  function regimeView(s, ix) {
    if (!s) return { ok: false, why: 'The regime read failed.' };
    if (s.available === false) return { ok: false, why: s.unavailable_reason || 'No regime label is stored.' };
    if (!s.regime_label) return { ok: false, why: 'No regime label is stored.' };
    var fr = s.data_freshness || {};
    var lag = fr.lag_sessions;
    var stale = fr.stale
      ? 'as of ' + (fredDay(fr.newest_bar || s.settled_close) || 'an unknown day')
        + (lag != null ? ', ' + lag + ' session' + (lag === 1 ? '' : 's') + ' old' : ', late')
      : null;
    var color = RS_LIME.indexOf(s.regime_key) !== -1 ? '#7CFF6B'
      : RS_VERMILION.indexOf(s.regime_key) !== -1 ? '#ff5c33' : '#8b98ad';
    var r = s.ma200_row || {};
    var row = r.available && (r.side === 'ABOVE' || r.side === 'BELOW') && Number.isFinite(Number(r.pct)) ? r : null;
    /* R-IV.1601(c)1: WHAT IS SETTLED, AND WHAT HAPPENED SINCE. The run on a session's night settles
       the session before it, so a Friday settles on Monday night and the whole weekend reads
       Thursday. Whenever the newest completed session (the server's last_settled_session) is newer
       than the newest settled bar, the card says so, and the 200-day sentence goes into the past
       tense with its day. */
    var nb = String(fr.newest_bar || s.settled_close || '').slice(0, 10);
    var ls = String(fr.last_settled_session || '').slice(0, 10);
    var settled = null, since = null;
    /* R-IV.1604(c)1, build 16: WHEN it settles comes from the server (data_freshness.settles_on:
       its own calendar, holidays included, and the same pass table the scheduler runs: 08:45 ET
       on a trading day, 10:00 ET Saturday, 21:30 ET). Only without it does the phone fall back to
       its own next-weekday-night guess. */
    var so = fr.settles_on && typeof fr.settles_on.words === 'string' && fr.settles_on.words ? fr.settles_on.words : null;
    if (nb && ls && nb < ls) {
      var n = Number(lag);
      settled = 'Settled through ' + dayWords(nb) + '. ' + (n > 1
        ? n + ' sessions since, through ' + dayWords(ls) + ', are not settled yet.'
        : dayWords(ls) + ' settles ' + (so || ET_WD.format(new Date(nextWeekday(ls) + 'T12:00:00Z')) + ' night') + '.');
      since = row ? sinceLine(row, ix, ls) : null;
    }
    return { ok: true, word: s.regime_label, color: color, row: row, age: closeOf(s.settled_close), stale: stale,
             settled: settled, since: since, settledDay: settled ? nb : null };
  }
  /* The one line computed from two numbers the phone already reads, marked unsettled: the 200-day
     level the regime settled with (ma200_row.ma) and a later SPY close from the index strip. The
     strip's `extra` is SPY's last price, frozen at the close once the session ends; while a newer
     session is under way its `prior_close` is the newest completed session's close. A strip that is
     degraded, flatlined or incoherent for SPY gives no line, never a guess. */
  function laterClose(ix, day) {
    if (!ix || ix.degraded || ix.flatline || (ix.incoherent || []).indexOf('SPY') !== -1) return null;
    var row = (ix.indices || []).filter(function (x) { return x.symbol === 'SPY'; })[0];
    if (!row) return null;
    var stripDay = etDate(row.as_of || ix.as_of);
    if (!stripDay) return null;
    var px = stripDay === day && ix.market_session && ix.market_session !== 'regular' ? Number(row.extra)
      : stripDay > day ? Number(row.prior_close) : NaN;
    return Number.isFinite(px) && px > 0 ? px : null;
  }
  function sinceLine(r, ix, day) {
    var ma = Number(r.ma), px = laterClose(ix, day);
    if (!(ma > 0) || px == null) return null;
    var p = (px / ma - 1) * 100, a = Math.abs(p).toFixed(1);
    return 'Since then: SPY closed ' + dayWords(day) + ' at ' + px.toFixed(2) + ', '
      + (a === '0.0' ? 'at that line' : 'about ' + a + '% ' + (p < 0 ? 'BELOW' : 'ABOVE') + ' that line') + ' (not yet settled).';
  }
  function ma200Line(r, asOf) {
    var side = r.side === 'BELOW' ? 'below' : 'above';
    var run = r.sessions != null ? ' for ' + r.sessions + ' session' + (r.sessions === 1 ? '' : 's') : '';
    return asOf ? 'At the ' + dayWords(asOf) + ' close, SPY was ' + side + ' its 200-day line' + run + '.'
      : 'SPY is ' + side + ' its 200-day line' + run + '.';
  }
  /* The settled line and the since line, under the 200-day sentence (Home and Market alike). */
  function settleLines(v) {
    return (v.settled ? '<span class="pv2-say pv2-settled">' + esc(v.settled) + '</span>' : '')
      + (v.since ? '<span class="pv2-say pv2-since">' + esc(v.since) + '</span>' : '');
  }
  function regimeCard(v) {
    if (!v.ok) return noDataCard('THE MARKET', v.why);
    var r = v.row;
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">THE MARKET</span>'
      + '<span class="pv2-word pv2-orbit" style="color:' + v.color + '">' + esc(v.word) + '</span>'
      + (r ? '<span class="pv2-say">' + esc(ma200Line(r, v.settledDay)) + '</span>' : '') + settleLines(v) + '</div>'
      + (r ? '<div class="pv2-split"><span class="pv2-q">SPY vs its 200-day' + (v.settledDay ? ', ' + esc(dayWords(v.settledDay)) : '') + '</span><span class="pv2-mono '
        + (r.side === 'BELOW' ? 'pv2-down' : 'pv2-up') + '" style="font-size:20px">' + signed(Number(r.pct), 1) + '%</span></div>' : '')
      + ageLine(v, v.age) + '</section>';
  }

  /* The index tile: /api/stable/index-strip, `value` = the day's % change; `incoherent` is skipped. */
  var IX_ORDER = ['SPY', 'QQQ', 'IWM', 'DIA', 'RSP', 'SMH'];
  function indexView(ix) {
    if (!ix) return { ok: false, why: 'The index read failed.' };
    if (ix.degraded) return { ok: false, why: 'The index feed reports itself degraded.' };
    var stale = ix.flatline ? staleOf(ix, 'the feed has stopped moving')
      : staleInSession(ix) ? staleOf(ix, 'late during the session') : null;
    var bad = ix.incoherent || [];
    var rows = [];
    IX_ORDER.forEach(function (sym) {
      var r = (ix.indices || []).filter(function (x) { return x.symbol === sym; })[0];
      if (r && r.value != null && Number.isFinite(Number(r.value)) && bad.indexOf(sym) === -1) rows.push({ sym: sym, v: Number(r.value) });
    });
    var spy = rows.filter(function (r) { return r.sym === 'SPY'; })[0];
    if (!spy) return { ok: false, why: 'There is no trustworthy SPY reading.' };
    var open = ix.market_session === 'regular';
    /* R-IV.1601(c)2: the chip carries its own day, so it cannot be read with the regime's date. */
    var t = Date.parse(isoUtc(ix.as_of));
    var day = open ? 'today' : Number.isFinite(t) ? ET_WD.format(new Date(t)) : null;
    return { ok: true, rows: rows, spy: spy.v, age: ageOf(ix.as_of), open: open, day: day, stale: stale };
  }
  /* Build 23 (R-IV.1613(c)): the overnight line, SERVED as text by /api/stable/overnight-line --
     the page never works out a session, a close or an age. Stale (over 15 min) is dimmed;
     a failed read says NO READING with its reason; closed names the next session. Display only. */
  /* Build 25 (R-IV.1614(c)1): when the ROUTE fails -- its own error answer, or no answer at all --
     the line says "Overnight line: NO READING" with the reason, as the desktop does. A failed read
     with no session to go by (the index strip unread) draws nothing: in session there is no line. */
  function olFailure(ol) {
    if (ol && ol.failed) {
      var s = live.ix && live.ix.market_session;
      return s != null && s !== 'regular' ? ol.failed : null;
    }
    if (ol && ol.drawn && ol.error && !ol.closed_text && !(ol.lines || []).length) return String(ol.error);
    return null;
  }
  function olBlock(ol, onlySpy) {
    var failed = olFailure(ol);
    if (failed) return '<div class="pv2-ol pv2-mono pv2-age" data-pv2-ol="no_reading" title="' + esc(failed) + '">'
      + esc('Overnight line: NO READING · ' + failed) + '</div>';
    if (!ol || !ol.drawn) return '';
    if (ol.closed_text) return '<div class="pv2-ol pv2-mono pv2-age" data-pv2-ol="closed">' + esc(ol.closed_text) + '</div>';
    return (ol.lines || []).filter(function (l) { return !onlySpy || l.symbol === 'SPY'; }).map(function (l) {
      return '<div class="pv2-ol pv2-mono pv2-age' + (l.state === 'stale' ? ' pv2-dimmed' : '') + '" data-pv2-ol="' + esc(l.state)
        + '"' + (l.reason ? ' title="' + esc(l.reason) + '"' : '') + '>' + esc(l.text) + '</div>';
    }).join('');
  }
  /* Build 27 (R-IV.1614(c)3): other markets, under the overnight lines on the Market screen, in
     every session, as the server WRITES each line. A failed read says NO READING with its reason. */
  function wlBlock(wl) {
    if (!wl) return '';
    var failed = wl.failed ? wl.failed : (wl.error && !(wl.lines || []).length ? String(wl.error) : null);
    /* As olFailure: a failed READ is drawn only when the hub's index read answered. With every
       read failing the card already says why, and R-IV.1566's no-data view carries no figure. */
    if (wl.failed && !(live.ix && live.ix.market_session != null)) return '';
    if (failed) return '<div class="pv2-wl pv2-mono pv2-age" data-pv2-wl="no_reading" title="' + esc(failed) + '">'
      + esc('Other markets: NO READING · ' + failed) + '</div>';
    return (wl.lines || []).map(function (l) {
      return '<div class="pv2-wl pv2-mono pv2-age' + (l.state === 'stale' ? ' pv2-dimmed' : '') + '" data-pv2-wl="' + esc(l.state)
        + '"' + (l.reason ? ' title="' + esc(l.reason) + '"' : '') + '>' + esc(l.text) + '</div>';
    }).join('');
  }
  function withOl(card, ol) {
    var b = olBlock(ol, false) + wlBlock(live.wl), i = card.lastIndexOf('</section>');
    return b && i >= 0 ? card.slice(0, i) + b + card.slice(i) : card;
  }
  function indexCard(v) {
    if (!v.ok) return noDataCard('INDEXES', v.why);
    var others = v.rows.filter(function (r) { return r.sym === 'QQQ' || r.sym === 'IWM'; });
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">INDEXES</span>'
      + '<span class="pv2-baseline"><span class="pv2-word pv2-mono ' + upDown(v.spy) + '">' + signed(v.spy, 2) + '%</span>'
      + '<span class="pv2-say">SPY ' + (v.open ? 'today' : 'on the day') + '</span></span></div>'
      + bars(v.rows, 2.0)
      + (others.length ? '<div class="pv2-chips">' + others.map(function (r) {
        return '<span class="pv2-chip pv2-mono ' + upDown(r.v) + '">' + r.sym + ' ' + signed(r.v, 2) + '%</span>';
      }).join('') + '</div>' : '')
      + ageLine(v, (v.age || '') + (v.open ? '' : ' · ' + REG_CLOSED)) + '</section>';
  }

  /* Sectors vs SPY: each sector's last 1-day % minus SPY's (v2.js renderSectorBars). */
  function sectorView(d, ix) {
    /* R-IV.1601(c)5 with R-IV.1602(c): outside the regular session the 1-day sector read has no
       series by design: say so, not "unavailable". */
    var closed = d && d.market_session != null ? d.market_session !== 'regular' : regularClosed();
    /* R-IV.1611(e)2 (build 20): outside the session the bars are a close, named by its date, and
       the weekend line names the day the sectors read again -- both from the server's calendar. */
    var closeDay = closed && d ? (dayWords(d.last_close_date) ? dayWords(d.last_close_date) + ' close' : 'the last close') : null;
    var reopen = d && d.next_regular_open ? openWords(d.next_regular_open) : null;
    if ((!d || !d.sectors || d.degraded) && closed) return { ok: false, closed: true, reopen: reopen };
    if (!d || !d.sectors || d.degraded) return { ok: false, why: 'The sector feed is unavailable.' };
    var stale = staleInSession(d) ? staleOf(d, 'late during the session') : null;
    var spyRow = ix && (ix.indices || []).filter(function (r) { return r.symbol === 'SPY'; })[0];
    var spy = spyRow && spyRow.value != null ? Number(spyRow.value) : null;
    if (spy == null || !Number.isFinite(spy) || (ix.incoherent || []).indexOf('SPY') !== -1) {
      return { ok: false, why: 'There is no trustworthy SPY reading to compare the sectors with.' };
    }
    var rows = d.sectors.map(function (s) {
      var ser = s.series || [], last = null;
      for (var i = ser.length - 1; i >= 0; i--) { if (ser[i] && ser[i].value != null) { last = ser[i]; break; } }
      return last ? { sym: s.symbol, v: Number(last.value) - spy, ts: last.ts } : null;
    }).filter(Boolean).sort(function (a, b) { return b.v - a.v; });
    if (!rows.length) return { ok: false, why: 'No sector readings yet.' };
    var lastTs = rows.map(function (r) { return Date.parse(isoUtc(r.ts)); }).filter(Number.isFinite)
      .sort(function (a, b) { return b - a; })[0];
    var spyTs = Date.parse(isoUtc(spyRow.as_of || ix.as_of));
    var mixed = Number.isFinite(lastTs) && Number.isFinite(spyTs) && Math.abs(lastTs - spyTs) > 120e3;
    return { ok: true, closeDay: closeDay, rows: rows, beating: rows.filter(function (r) { return r.v > 0; }).length,
      age: Number.isFinite(lastTs) ? ageOf(new Date(lastTs).toISOString()) : null, mixed: mixed, stale: stale };
  }
  function sectorCard(v) {
    if (v.closed) {
      return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">SECTORS VS SPY</span>'
        + '<span class="pv2-word pv2-state" style="color:#8b98ad">NO READING</span>'
        + '<span class="pv2-say">' + esc(REG_CLOSED + ' · the sectors read again at ' + (v.reopen || '9:30 ET') + '.') + '</span></div></section>';
    }
    if (!v.ok) return noDataCard('SECTORS VS SPY', v.why);
    var top = v.rows[0], bot = v.rows[v.rows.length - 1];
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">SECTORS VS SPY</span>'
      + '<span class="pv2-baseline"><span class="pv2-word pv2-mono">' + v.beating + ' of ' + v.rows.length + '</span>'
      + '<span class="pv2-say">' + esc('beating SPY ' + (v.closeDay ? '· ' + v.closeDay : 'today')) + '</span></span></div>'
      + bars(v.rows, 2.0)
      + '<div class="pv2-chips"><span class="pv2-chip pv2-mono ' + upDown(top.v) + '">' + esc(top.sym) + ' ' + signed(top.v, 2) + '</span>'
      + '<span class="pv2-chip pv2-mono ' + upDown(bot.v) + '">' + esc(bot.sym) + ' ' + signed(bot.v, 2) + '</span></div>'
      + ageLine(v, v.mixed ? 'mixed: sector and SPY readings minutes apart' : (v.age || '')) + '</section>';
  }

  /* ── Flow (piece 2) ──────────────────────────────────────────────────────
     The tide: /api/board/tide, worded by the desktop's OWN rule (window.__v2.tideView), never a
     copy of it. Unusual flow and sector flow: /api/flow/radar, which needs sign-in (R-IV.1574(d)3). */
  var TIDE_COLOR = { 'val-up': '#7CFF6B', 'val-down': '#ff5c33' };
  function signInCard(label) {
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">' + label + '</span>'
      + '<span class="pv2-say">This needs you signed in to the hub.</span></div>'
      + '<a class="pv2-signin pv2-mono" href="/app?phone=v2">Sign in</a></section>';
  }
  function tideCardView(t) {
    var rule = window.__v2 && window.__v2.tideView;
    if (!rule) return { ok: false, why: 'The desktop tide rule is not loaded on this page.' };
    if (!t) return { ok: false, why: 'The tide read failed.' };
    var closed = t.market_session != null && t.market_session !== 'regular';
    var has = t.tide && t.tide.net_call_premium != null && t.tide.net_put_premium != null;
    if (!has && !closed) return { ok: false, why: t.degraded ? 'The tide feed reports no reading.' : 'There is no tide reading.' };
    var stale = has && staleInSession(t) ? staleOf(t, 'late during the session') : null;
    var tv = rule(t, null, closed);
    return { ok: true, tv: tv, age: has ? ageOf(t.as_of) : null, closed: closed, stale: stale };
  }
  function tideCard(v) {
    if (!v.ok) return noDataCard('MARKET TIDE', v.why);
    var tv = v.tv;
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">MARKET TIDE</span>'
      + '<span class="pv2-baseline"><span class="pv2-word ' + (isStateWord(tv.word) ? 'pv2-state' : 'pv2-orbit') + '" style="color:' + (TIDE_COLOR[tv.cls] || '#8b98ad') + '">'
      + esc(tv.word) + '</span>' + (tv.lean ? '<span class="pv2-say pv2-mono">' + esc(tv.lean) + '</span>' : '') + '</span>'
      /* R-IV.1602(c): outside the regular session the phone says options are closed, never the
         desktop rule's "market closed" (v2.js keeps its own line until the review is ruled). */
      + '<span class="pv2-say">' + esc(v.closed ? OPT_CLOSED : tv.line2) + '</span></div>'
      + ageLine(v, (v.age ? v.age + ' · ' : '') + 'whole market, options flow since the open') + '</section>';
  }
  /* The radar's own emptiness and age; the session is the tide's (the server's answer). */
  function radarView(res, session) {
    if (res.status === 401) return { ok: false, signin: true };
    var r = res.data;
    if (!r) return { ok: false, why: 'The flow read failed.' };
    if (r.source === 'none' || (r.market_pulse && r.market_pulse.flow_data_available === false)) {
      return { ok: false, why: 'No options flow has been collected yet.' };
    }
    var stale = session === 'regular' && Number(r.data_age_seconds) > 900
      ? staleWords(new Date(Date.now() - Number(r.data_age_seconds) * 1000).toISOString(), 'late during the session') : null;
    var age = r.data_age_seconds != null ? Math.round(Number(r.data_age_seconds) / 60) + ' min old' : 'age not known';
    return { ok: true, r: r, age: age + (r.source === 'db_fallback' ? ' · from the stored ledger' : ''), stale: stale };
  }
  var SENT = { BULLISH: 'pv2-up', BEARISH: 'pv2-down' };
  function flowRow(tk, sentiment, premium, note) {
    return '<div class="pv2-line"><span class="pv2-tk pv2-mono">' + esc(tk) + '</span>'
      + '<span class="pv2-chg pv2-mono ' + (SENT[sentiment] || '') + '">' + esc((sentiment || '').toLowerCase()) + '</span>'
      + '<span class="pv2-note">' + esc(premium || '') + (note ? ' · ' + esc(note) : '') + '</span></div>';
  }
  function unusualCard(v) {
    if (v.signin) return signInCard('UNUSUAL FLOW');
    if (!v.ok) return noDataCard('UNUSUAL FLOW', v.why);
    var rows = (v.r.watchlist_unusual || []).slice(0, 5);
    /* R-IV.1584(c): what "against the price" means, in one plain line, only when a row says it.
       The rule is the server's (api/flow_radar.py, DIVERGENCE_RULE): the ticker's options premium
       leans BULLISH while the stock is down more than 0.5% today, or BEARISH while it is up more. */
    var against = rows.some(function (w) { return w.divergence; });
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">UNUSUAL FLOW</span>'
      + '<span class="pv2-say">' + (rows.length ? 'Watchlist names with lopsided options flow.' : 'Nothing unusual on the watchlist.') + '</span>'
      + (against ? '<span class="pv2-small">Against the price: the options money leans the opposite way from the stock\'s move today (more than 0.5%).</span>' : '')
      + '</div>'
      + (rows.length ? '<div class="pv2-rows">' + rows.map(function (w) {
        return flowRow(w.ticker, w.sentiment, w.premium_display, w.divergence ? 'against the price' : '');
      }).join('') + '</div>' : '')
      + ageLine(v, v.age + ' · each ticker\'s own flow') + '</section>';
  }
  function sectorFlowCard(v) {
    if (v.signin) return signInCard('SECTOR FLOW');
    if (!v.ok) return noDataCard('SECTOR FLOW', v.why);
    var rows = (v.r.sector_flow || []).slice(0, 5);
    if (!rows.length) return noDataCard('SECTOR FLOW', 'No sector has flow yet.');
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">SECTOR FLOW</span>'
      + '<span class="pv2-say">Biggest options premium, by sector.</span></div>'
      + '<div class="pv2-rows">' + rows.map(function (s) {
        return flowRow(s.etf, s.sentiment, s.premium_display, s.ticker_count != null ? s.ticker_count + ' names' : '');
      }).join('') + '</div>'
      + ageLine(v, v.age + ' · polled names only, not the whole market') + '</section>';
  }

  /* ── Backdrop (R-IV.1566(e)3): yields and the curve, USD carry, and the River link ─────────
     /api/yield-curve (the desktop YIELD CURVE box's read; FRED closes plus the verified intraday
     tick) and /api/stable/fx (the desktop USD CARRY tile's read). Neither needs sign-in. Whether
     a tenor's headline is the LIVE tick or FRED's settled close is the desktop's own rule,
     window.__v2.ycLiveHead (R-IV.1363(c)), never a copy. "Closed" is the server's own session
     from the FX read; unknown is NOT closed, as on the desktop. */
  var ET_HM = new Intl.DateTimeFormat('en-GB', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hour12: false });
  function fredDay(d) { return d ? ET_DAY.format(new Date(String(d).slice(0, 10) + 'T12:00:00Z')) : ''; }
  function bp(v) { return v == null || !Number.isFinite(Number(v)) ? '' : signed(Number(v), 1) + 'bp'; }
  /* One tenor's headline: the live tick where the desktop rule allows it, else FRED's close. */
  function tenorHead(d, t, closed, rule) {
    if (!t || t.level_pct == null) return null;
    var b = ((d.intraday && d.intraday.tenors) || {})[t.tenor];
    if (rule(t.tenor, b, closed)) {
      var hm = '';
      try { hm = ET_HM.format(new Date(b.as_of)) + ' ET'; } catch (_) { hm = ''; }
      return { tenor: t.tenor, live: true, pct: Number(b.last_pct), chg: b.change_bp, stamp: 'live ' + hm + ', change since today\'s open',
               fred: Number(t.level_pct), fredDay: fredDay(t.as_of) };
    }
    return { tenor: t.tenor, live: false, pct: Number(t.level_pct), chg: t.change_bp,
             stamp: 'FRED close of ' + fredDay(t.as_of), fred: Number(t.level_pct), fredDay: fredDay(t.as_of) };
  }
  function yieldsView(d, closed) {
    var rule = window.__v2 && window.__v2.ycLiveHead;
    if (!rule) return { ok: false, why: 'The desktop yield rule is not loaded on this page.' };
    if (!d) return { ok: false, why: 'The yield curve read failed.' };
    if (d.error || !d.tenors || !d.tenors.length) return { ok: false, why: d.error ? String(d.error) : 'The yield curve read returned no tenors.' };
    var by = {};
    d.tenors.forEach(function (t) { by[t.tenor] = t; });
    var ten = by['10Y'];
    if (!ten || ten.level_pct == null) {
      return { ok: false, why: '10Y: ' + ((ten && ten.unavailable_reason) || 'FRED returned no usable observation.') };
    }
    var head = tenorHead(d, ten, closed, rule);
    var side = ['3M', '2Y', '30Y'].map(function (k) { return tenorHead(d, by[k], closed, rule); }).filter(Boolean);
    var intra = (d.intraday && d.intraday.tenors) || {};
    var pts = d.tenors.filter(function (t) { return t.level_pct != null; }).map(function (t) {
      var b = intra[t.tenor];
      return { tenor: t.tenor, fred: Number(t.level_pct), ago: t.month_ago_pct == null ? null : Number(t.month_ago_pct),
               tick: b && b.verified && b.last_pct != null ? Number(b.last_pct) : null };
    });
    return { ok: true, head: head, side: side, pts: pts, closed: closed, label: ten.label || null };
  }
  /* The curve: FRED's closes solid, a month ago dashed, the live tick dotted (desktop's three
     series, the same conditions: the dashed line only with history, the dotted only with two). */
  function curveSvg(pts) {
    if (pts.length < 2) return '';
    var all = [];
    pts.forEach(function (p) { all.push(p.fred); if (p.ago != null) all.push(p.ago); if (p.tick != null) all.push(p.tick); });
    var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), rng = (hi - lo) || 0.1;
    var W = 300, H = 64, padY = 6, step = W / (pts.length - 1);
    var y = function (v) { return (padY + (H - 2 * padY) * (1 - (v - lo) / rng)).toFixed(1); };
    var path = function (key) {
      var d = '', pen = false;
      pts.forEach(function (p, i) {
        var v = p[key];
        if (v == null) { pen = false; return; }
        d += (pen ? 'L' : 'M') + (i * step).toFixed(1) + ',' + y(v); pen = true;
      });
      return d;
    };
    var ticks = pts.filter(function (p) { return p.tick != null; }).length;
    var hasAgo = pts.some(function (p) { return p.ago != null; });
    return '<svg class="pv2-curve" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" role="img" aria-label="'
      + esc('Yield curve, FRED closes: ' + pts.map(function (p) { return p.tenor + ' ' + p.fred.toFixed(2) + '%'; }).join(', ')) + '">'
      + (hasAgo ? '<path d="' + path('ago') + '" fill="none" stroke="rgba(139,152,173,0.65)" stroke-width="1.4" stroke-dasharray="4 3"/>' : '')
      + '<path d="' + path('fred') + '" fill="none" stroke="#14b8a6" stroke-width="2"/>'
      + (ticks >= 2 ? '<path d="' + path('tick') + '" fill="none" stroke="rgba(94,234,212,0.85)" stroke-width="1.4" stroke-dasharray="2 2"/>' : '')
      + pts.map(function (p, i) {
        return '<circle cx="' + (i * step).toFixed(1) + '" cy="' + y(p.fred) + '" r="2.6" fill="#14b8a6"/>';
      }).join('') + '</svg>'
      /* The tenor names as plain text under the curve, not SVG text: the SVG stretches to the card. */
      + '<span class="pv2-ends pv2-mono">' + pts.map(function (p) { return '<span>' + esc(p.tenor) + '</span>'; }).join('') + '</span>';
  }
  function yieldsCard(v) {
    if (!v.ok) return noDataCard('YIELDS', v.why);
    var h = v.head;
    var words = h.live
      ? 'Live 10-year tick; the change is since today\'s open. FRED\'s settled close was ' + h.fred.toFixed(2) + '% on ' + h.fredDay + '.'
      : (v.closed ? REG_CLOSED + ': FRED\'s last settled close.' : 'FRED\'s settled close; no live tick for the 10-year now.');
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">YIELDS · 10-YEAR</span>'
      + '<span class="pv2-baseline"><span class="pv2-word pv2-mono">' + h.pct.toFixed(2) + '%</span>'
      + (h.chg != null ? '<span class="pv2-say pv2-mono ' + upDown(h.chg) + '">' + bp(h.chg) + '</span>' : '') + '</span>'
      + '<span class="pv2-say">' + esc(words) + '</span></div>'
      + curveSvg(v.pts)
      + (v.side.length ? '<div class="pv2-chips">' + v.side.map(function (s) {
        return '<span class="pv2-chip pv2-mono" title="' + esc(s.stamp) + '">' + s.tenor + ' ' + s.pct.toFixed(2) + '%'
          + (s.chg != null ? ' <span class="' + upDown(s.chg) + '">' + bp(s.chg) + '</span>' : '') + '</span>';
      }).join('') + '</div>' : '')
      + '<span class="pv2-age pv2-mono">' + esc(h.stamp + (v.closed ? ' · ' + REG_CLOSED : '')) + '</span></section>';
  }

  /* The curve's shape word and its two spreads, FRED's own (the desktop box's header). */
  function spark(vals, w, h) {
    vals = (vals || []).map(Number).filter(Number.isFinite);
    if (vals.length < 2) return '';
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals), rng = (hi - lo) || 1, step = w / (vals.length - 1);
    var d = vals.map(function (v, i) { return (i ? 'L' : 'M') + (i * step).toFixed(1) + ',' + (h - ((v - lo) / rng) * h).toFixed(1); }).join(' ');
    var zero = lo < 0 && hi > 0 ? '<line x1="0" x2="' + w + '" y1="' + (h - ((0 - lo) / rng) * h).toFixed(1) + '" y2="' + (h - ((0 - lo) / rng) * h).toFixed(1) + '" stroke="#3a4a63" stroke-width="1"/>' : '';
    return '<svg class="pv2-spark" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true">' + zero
      + '<path d="' + d + '" fill="none" stroke="#14b8a6" stroke-width="1.6"/></svg>';
  }
  function curveView(d) {
    if (!d || d.error || !d.spreads) return { ok: false, why: d && d.error ? String(d.error) : 'The yield curve read failed.' };
    var s2 = d.spreads['2s10s'], s3 = d.spreads['3m10s'];
    if (!s2 || s2.bp == null) return { ok: false, why: '2s10s: FRED returned no usable observation.' };
    var ui = (s2 && s2.un_inverted) || (s3 && s3.un_inverted);
    return { ok: true, word: (d.shape && d.shape.word) || null, basis: (d.shape && d.shape.basis) || '',
             s2: s2, s3: s3, flag: ui ? ui.flag : null, asOf: d.as_of_spreads || d.as_of };
  }
  function spreadChip(name, s) {
    if (!s || s.bp == null) return '';
    return '<span class="pv2-chip pv2-mono">' + name + ' ' + signed(Number(s.bp), 0) + 'bp'
      + (s.change_bp != null ? ' <span class="' + upDown(s.change_bp) + '">' + bp(s.change_bp) + '</span>' : '')
      + (s.label ? ' · ' + esc(s.label) : '') + '</span>';
  }
  function curveCard(v) {
    if (!v.ok) return noDataCard('THE CURVE', v.why);
    var n = (v.s2.spark || []).length;
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">THE CURVE</span>'
      + '<span class="pv2-word pv2-orbit" style="color:' + (v.word === 'INVERTED' ? '#ff5c33' : '#e2e8f0') + '">' + esc(v.word || '—') + '</span>'
      + '<span class="pv2-say">' + esc(v.flag || v.basis) + '</span></div>'
      + spark(v.s2.spark, 300, 40)
      + '<span class="pv2-ends"><span>' + (n ? n + ' sessions ago' : '') + '</span><span>2s10s</span></span>'
      + '<div class="pv2-chips">' + spreadChip('2s10s', v.s2) + spreadChip('3m10s', v.s3) + '</div>'
      /* R-IV.1601(c)6: the date of the value shown. 2s10s is FRED's own spread series (T10Y2Y),
         whose newest print can be a day newer than the tenor levels on the Yields card above. */
      + '<span class="pv2-age pv2-mono">' + esc('FRED\'s 2s10s series, as of ' + fredDay(v.s2.as_of || v.asOf)) + '</span></section>';
  }

  /* USD CARRY: the dollar index and whatever other rows the FX read serves (loadFx). */
  function fxView(f) {
    if (!f) return { ok: false, why: 'The FX read failed.' };
    if (f.degraded) return { ok: false, why: 'The FX feed reports itself degraded.' };
    var stale = f.flatline ? staleOf(f, 'the feed has stopped moving')
      : staleInSession(f) ? staleOf(f, 'late during the session') : null;
    var rows = (f.fx || []).filter(function (r) { return r.level != null && Number.isFinite(Number(r.level)); });
    var dxy = rows.filter(function (r) { return r.symbol === 'DXY'; })[0];
    if (!dxy) return { ok: false, why: 'There is no dollar index reading.' };
    return { ok: true, dxy: dxy, others: rows.filter(function (r) { return r !== dxy; }), age: ageOf(f.as_of),
             open: f.market_session === 'regular', stale: stale };
  }
  function pct(v) { return v == null || !Number.isFinite(Number(v)) ? '' : signed(Number(v), 2) + '%'; }
  function fxCard(v) {
    if (!v.ok) return noDataCard('USD CARRY', v.why);
    var d = v.dxy;
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">USD CARRY · DOLLAR INDEX</span>'
      + '<span class="pv2-baseline"><span class="pv2-word pv2-mono">' + Number(d.level).toFixed(2) + '</span>'
      + '<span class="pv2-say pv2-mono ' + upDown(d.day_change_pct) + '">' + pct(d.day_change_pct) + '</span></span>'
      /* R-IV.1601(c)6: name only what the card shows (the FX read serves DXY and USDJPY today). */
      + '<span class="pv2-say">' + esc('The dollar index' + (v.others.length
        ? ', with ' + v.others.slice(0, 3).map(function (r) { return r.symbol; }).join(', ') : '') + '.') + '</span></div>'
      + spark((d.series || []).map(function (p) { return p.value; }), 300, 36)
      + (v.others.length ? '<div class="pv2-chips">' + v.others.slice(0, 3).map(function (r) {
        return '<span class="pv2-chip pv2-mono">' + esc(r.symbol) + ' ' + Number(r.level).toFixed(2)
          + ' <span class="' + upDown(r.day_change_pct) + '">' + pct(r.day_change_pct) + '</span></span>';
      }).join('') + '</div>' : '')
      + ageLine(v, (v.age || 'age not known') + (v.open ? '' : ' · ' + REG_CLOSED)) + '</section>';
  }

  /* The River has no page of its own: it is a desktop tile. The link opens the classic page for
     this one visit (?phone=peek, never remembered) at the River tile. */
  function riverCard() {
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">RIVER</span>'
      + '<span class="pv2-say">Signals, regime shifts, flow and headlines in one stream, on the classic page.</span></div>'
      + '<a class="pv2-link pv2-mono" href="/app?phone=peek#riverTile">Open the River</a></section>';
  }

  /* ── Fear and Crowd (piece 4, R-IV.1566(e)4) ─────────────────────────────────────────────
     /api/fear-price and /api/crowd: the desktop FEAR PRICE and CROWD tiles' own reads (v2.js
     AGORA_LIVE). Neither needs sign-in. The words, sides and colours follow those tiles:
     a positive gap (implied over realized) is RICH and teal, not lime; a crowded side is
     notable (teal), never bull or bear; one axis for both gauges, bears crowded on the left. */
  var LEAN_HEX = { 'strong-bear': '#ff5c33', 'bear': '#ff5c33', 'neutral': '#8b98ad', 'notable': '#14b8a6',
                   'bull': '#7CFF6B', 'strong-bull': '#7CFF6B' };
  /* Some server text arrives double-encoded (UTF-8 read as Windows-1252: "Â·" for "·", "â†’" for
     "→"). Undo exactly that and nothing else: a string that does not round-trip stays as it was. */
  var CP1252 = { 0x20AC: 0x80, 0x201A: 0x82, 0x0192: 0x83, 0x201E: 0x84, 0x2026: 0x85, 0x2020: 0x86, 0x2021: 0x87,
    0x02C6: 0x88, 0x2030: 0x89, 0x0160: 0x8A, 0x2039: 0x8B, 0x0152: 0x8C, 0x017D: 0x8E, 0x2018: 0x91, 0x2019: 0x92,
    0x201C: 0x93, 0x201D: 0x94, 0x2022: 0x95, 0x2013: 0x96, 0x2014: 0x97, 0x02DC: 0x98, 0x2122: 0x99, 0x0161: 0x9A,
    0x203A: 0x9B, 0x0153: 0x9C, 0x017E: 0x9E, 0x0178: 0x9F };
  function fixText(v) {
    var s = String(v == null ? '' : v);
    if (!/[\u00c2\u00c3\u00e2]/.test(s) || typeof TextDecoder === 'undefined') return s;
    var bytes = [];
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c < 256) bytes.push(c);
      else if (CP1252[c] != null) bytes.push(CP1252[c]);
      else return s;
    }
    try { return new TextDecoder('utf-8', { fatal: true }).decode(new Uint8Array(bytes)); } catch (e) { return s; }
  }

  function fearView(m) {
    if (!m) return { ok: false, why: 'The fear price read failed.' };
    if (m._mock) return { ok: false, why: 'The fear price is serving sample figures, not a reading.' };
    if (!m.headline) return { ok: false, why: fixText(m.reason || m.headline_basis || 'The fear price read returned no headline.') };
    var gaps = (m.gaps || []).map(function (g) {
      var v = g.pts == null ? null : Number(g.pts);
      return { sym: g.ticker, v: Number.isFinite(v) ? v : null };
    });
    var cv = m.curve || {}, sk = m.skew || {}, em = m.expected_move || {};
    return { ok: true, word: fixText(m.headline), color: LEAN_HEX[m.headline_lean] || LEAN_HEX.neutral,
             basis: fixText(m.headline_basis), gaps: gaps, curve: cv.label ? fixText(cv.label) : null,
             skew: sk.pct_label ? fixText(sk.pct_label) : null,
             move: em.available !== false && em.value ? (em.approx ? '≈ ' : '') + fixText(em.value) : null,
             moveDays: em.days ? fixText(em.days) : '', age: ageOf(m.as_of), settled: m.settled_close || null };
  }
  /* R-IV.1601(c)3: the read's age is the fetch, not the data. Outside the regular session the
     card says the day of the close its figures come from ("as of Fri 12/4's close"), and, being a
     premium card, that options are closed (R-IV.1602(c)). */
  function fearAge(v) {
    return regularClosed() && v.settled ? 'as of ' + dayWords(v.settled) + '\'s close · ' + OPT_CLOSED : v.age;
  }
  /* Implied minus realized, per index: centred bars, CHEAP left and RICH right (the desktop's
     ±10-point scale). An index with no reading keeps its row and says so. */
  function gapBars(rows) {
    return '<div class="pv2-bars" role="img" aria-label="'
      + esc('Implied minus realized volatility: ' + rows.map(function (r) {
        return r.sym + ' ' + (r.v == null ? 'no reading' : signed(r.v, 1) + ' points');
      }).join(', ')) + '">'
      + rows.map(function (r) {
        var w = r.v == null ? 0 : Math.min(Math.abs(r.v), 10) / 10 * 50;
        var st = r.v == null ? '' : (r.v >= 0 ? 'left:50%;width:' + w.toFixed(2) + '%;background:#14b8a6'
          : 'left:' + (50 - w).toFixed(2) + '%;width:' + w.toFixed(2) + '%;background:#8b98ad');
        return '<div class="pv2-bars-row"><span class="pv2-bars-sym pv2-mono">' + esc(r.sym) + '</span>'
          + '<span class="pv2-bars-track"><i style="' + st + '"></i></span>'
          + '<span class="pv2-bars-val pv2-mono">' + (r.v == null ? '—' : signed(r.v, 1)) + '</span></div>';
      }).join('') + '</div>'
      + '<span class="pv2-ends pv2-mono"><span>◀ CHEAP</span><span>RICH ▶</span></span>';
  }
  function fearCard(v) {
    if (!v.ok) return noDataCard('FEAR PRICE', v.why);
    var chips = [];
    if (v.curve) chips.push('VIX curve ' + v.curve);
    if (v.skew) chips.push('Put demand ' + v.skew);
    if (v.move) chips.push('SPY move ' + v.move + (v.moveDays ? ' · ' + v.moveDays : ''));
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">FEAR PRICE</span>'
      + '<span class="pv2-word ' + (isStateWord(v.word) ? 'pv2-state' : 'pv2-orbit') + '" style="color:' + v.color + '">' + esc(v.word) + '</span>'
      + '<span class="pv2-say">' + esc(v.basis) + '</span></div>'
      + gapBars(v.gaps)
      + (chips.length ? '<div class="pv2-chips">' + chips.map(function (c) {
        return '<span class="pv2-chip pv2-mono">' + esc(c) + '</span>';
      }).join('') + '</div>' : '')
      + '<span class="pv2-age pv2-mono">' + esc((fearAge(v) ? fearAge(v) + ' · ' : '') + 'implied minus 20-day realized') + '</span></section>';
  }

  var CROWD_PLOT = { 'FUTURES': function (p) { return p; }, 'PUT/CALL': function (p) { return 100 - p; } };
  function crowdView(m) {
    if (!m) return { ok: false, why: 'The crowd read failed.' };
    if (m._mock) return { ok: false, why: 'The crowd read is serving sample figures, not a reading.' };
    var rows = m.rows || [];
    var by = {};
    rows.forEach(function (r) { by[r.key] = r; });
    if (!by['FUTURES'] && !by['PUT/CALL']) return { ok: false, why: 'The crowd read returned no rows.' };
    var word = m.headline ? fixText(m.headline).replace(/^CROWD\s+/i, '') : null;
    var lean = m.headline_lean;
    return { ok: true, word: word, color: (!lean || lean === 'neutral') ? '#e2e8f0' : (LEAN_HEX[lean] || '#e2e8f0'),
             basis: fixText(m.headline_basis), fut: by['FUTURES'] || null, pc: by['PUT/CALL'] || null,
             si: by['SHORT INT'] || null, age: ageOf(m.as_of) };
  }
  function gauge(name, r, line) {
    if (!r) {
      return '<div class="pv2-gauge-row"><span class="pv2-q">' + esc(name) + '</span>'
        + '<span class="pv2-small">— the crowd read did not include this row</span></div>';
    }
    var plot = CROWD_PLOT[r.key];
    var has = r.pct != null && Number.isFinite(Number(r.pct)) && plot;
    var at = has ? Math.max(0, Math.min(100, plot(Number(r.pct)))) : null;
    return '<div class="pv2-gauge-row"><span class="pv2-split"><span class="pv2-q">' + esc(name) + '</span>'
      + '<span class="pv2-mono pv2-small">' + esc(line) + '</span></span>'
      + '<span class="pv2-gauge" role="img" aria-label="' + esc(name + ': ' + (has ? fixText(r.pct_label) + ' percentile' : 'not ranked')) + '">'
      + '<i style="left:10%"></i><i style="left:50%"></i><i style="left:90%"></i>'
      + (has ? '<b class="' + (r.thin ? 'pv2-thin' : '') + '" style="left:' + at.toFixed(1) + '%"></b>' : '') + '</span></div>';
  }
  function crowdCard(v) {
    if (!v.ok) return noDataCard('CROWD', v.why);
    var f = v.fut, pc = v.pc, si = v.si;
    var futLine = f ? fixText(f.value || '—') + (f.as_of ? ' · as of ' + fredDay(f.as_of) : '') + (f.thin ? ' · short history' : '') : '';
    var pcDays = pc ? ((/(\d+)D/.exec(fixText(pc.sub || '')) || [])[1] || '?') : '';
    var pcLine = pc ? fixText(pc.value || '—') + ' over ' + pcDays + ' days' + (pc.thin ? ' · short history' : '') : '';
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">CROWD</span>'
      + '<span class="pv2-word ' + (isStateWord(v.word) ? 'pv2-state' : 'pv2-orbit') + '" style="color:' + v.color + '">' + esc(v.word || '—') + '</span>'
      + '<span class="pv2-say">' + esc(v.basis) + '</span></div>'
      + '<span class="pv2-ends pv2-mono"><span>◀ BEARS CROWDED</span><span>BULLS CROWDED ▶</span></span>'
      + gauge('Futures positioning', f, futLine)
      + gauge('Put/call · UW flow', pc, pcLine)
      + (si && si.value != null ? '<div class="pv2-chips"><span class="pv2-chip pv2-mono">'
        + esc((si.symbol ? si.symbol + ' ' : '') + 'short interest ' + si.value + ' days to cover')
        + (si.crowded_short === true ? ' · CROWDED SHORT' : '') + '</span></div>' : '')
      + '<span class="pv2-age pv2-mono">' + esc((regularClosed() ? REG_CLOSED + ' · ' : v.age ? v.age + ' · ' : '') + 'context, not a signal'
        + (si && si.attribution ? ' · short interest: ' + fixText(si.attribution) : '')) + '</span></section>';
  }
  /* Home's "What options charge": the fear word, its basis, and the crowd beside it. */
  function homeFear(fv, cv) {
    if (!fv.ok) return '<span class="pv2-word pv2-state pv2-nodata">NO DATA</span><span class="pv2-say">' + esc(fv.why) + '</span>';
    var chips = [];
    if (cv.ok && cv.word) chips.push('<span class="pv2-chip pv2-mono">Crowd: ' + esc(cv.word.toLowerCase()) + '</span>');
    if (fv.skew) chips.push('<span class="pv2-chip pv2-mono">Put demand ' + esc(fv.skew) + '</span>');
    return '<span class="pv2-word ' + (isStateWord(fv.word) ? 'pv2-state' : 'pv2-orbit') + '" style="color:' + fv.color + '">' + esc(fv.word) + '</span>'
      + '<span class="pv2-say">' + esc(fv.basis) + '</span>'
      + (chips.length ? '<span class="pv2-chips">' + chips.join('') + '</span>' : '')
      + '<span class="pv2-age pv2-mono">' + esc(fearAge(fv) || '') + '</span>';
  }

  /* ── Breadth and Leaders (piece 5, R-IV.1566(e)5) ─────────────────────────────────────────
     Three reads the desktop already makes, none needing sign-in: breadth from /api/stable/regime
     (the BREADTH panel's own payload: the themed watchlist, settled close), movers from
     /api/stable/movers (Yahoo's whole-market day gainers and losers, price $2+ and volume 500k+),
     themes from /api/stable/themes (the nightly ranking). Colours follow the desktop: a breadth
     share at 60%+ is lime, at 40% or less vermilion, between teal; DOMINANT lime, EMERGING teal,
     FADING / DETERIORATING vermilion. */
  function breadthTone(v) { return v >= 60 ? '#7CFF6B' : v <= 40 ? '#ff5c33' : '#14b8a6'; }
  function breadthView(rg) {
    if (!rg) return { ok: false, why: 'The breadth read failed.' };
    if (rg.degraded) return { ok: false, why: fixText(rg.degraded_reason || 'The breadth feed reports itself degraded.') };
    var b = rg.breadth || {};
    var v50 = b.pct_above_50dma == null ? NaN : Number(b.pct_above_50dma);
    if (!Number.isFinite(v50)) return { ok: false, why: 'The breadth read has no 50-day figure.' };
    var lag = rg.anchor_lag && rg.anchor_lag.sessions_behind;
    var day = fredDay(rg.metrics_date) || 'an unknown day';
    /* R-IV.1601(c)4: outside the regular session a feed that does not move is not a fault. A
       reading sessions behind stays amber; a current one says so in the plain age line. */
    var closed = regularClosed();
    var stale = lag != null && Number(lag) > 0 ? 'as of ' + day + ', ' + lag + ' session' + (Number(lag) === 1 ? '' : 's') + ' old'
      : rg.flatline && !closed ? 'as of ' + day + ' · the feed has stopped moving'
      : rg.degraded_reason ? 'as of ' + day + ' · ' + fixText(rg.degraded_reason) : null;
    return { ok: true, b: b, v50: v50, total: b.total, word: rg.regime_label ? fixText(rg.regime_label) : null,
             day: rg.metrics_date, stale: stale, closed: closed };
  }
  /* Fill bars from zero to 100, with the half-way mark (the desktop breadth gauges). */
  function fillBars(rows) {
    return '<div class="pv2-bars" role="img" aria-label="' + esc(rows.map(function (r) {
      return r.name + ' ' + (r.v == null ? 'no reading' : Math.round(r.v) + '%'); }).join(', ')) + '">'
      + rows.map(function (r) {
        var w = r.v == null ? 0 : Math.max(0, Math.min(100, r.v));
        return '<div class="pv2-bars-row"><span class="pv2-bars-sym pv2-mono">' + esc(r.name) + '</span>'
          + '<span class="pv2-bars-track"><i style="left:0;width:' + w.toFixed(1) + '%;background:' + (r.v == null ? 'transparent' : breadthTone(r.v)) + '"></i></span>'
          + '<span class="pv2-bars-val pv2-mono">' + (r.v == null ? '—' : Math.round(r.v) + '%') + '</span></div>';
      }).join('') + '</div>';
  }
  function n_(v) { return v == null ? '—' : String(v); }
  function breadthCard(v) {
    if (!v.ok) return noDataCard('BREADTH', v.why);
    var b = v.b;
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">BREADTH</span>'
      + '<span class="pv2-baseline"><span class="pv2-word pv2-mono" style="color:' + breadthTone(v.v50) + '">' + Math.round(v.v50) + '%</span>'
      + '<span class="pv2-say">above their 50-day average</span></span>'
      + '<span class="pv2-say">' + esc('Of the ' + (v.total != null ? v.total + ' ' : '') + 'names on the themed watchlist'
        + (v.word ? '; the watchlist reads ' + v.word : '') + '.') + '</span></div>'
      + fillBars([{ name: '20d', v: b.pct_above_20dma == null ? null : Number(b.pct_above_20dma) },
                  { name: '50d', v: v.v50 },
                  { name: '200d', v: b.pct_above_200dma == null ? null : Number(b.pct_above_200dma) }])
      + '<div class="pv2-chips">'
      + '<span class="pv2-chip pv2-mono">20-day highs <span class="pv2-up">' + n_(b.new_high_20d) + '</span> · lows <span class="pv2-down">' + n_(b.new_low_20d) + '</span></span>'
      + '<span class="pv2-chip pv2-mono">52-week highs <span class="pv2-up">' + n_(b.new_high_52w) + '</span> · lows <span class="pv2-down">' + n_(b.new_low_52w) + '</span></span>'
      + '<span class="pv2-chip pv2-mono">Up 3%+ <span class="pv2-up">' + n_(b.up_3) + '</span> · down 3%+ <span class="pv2-down">' + n_(b.down_3) + '</span></span>'
      + '</div>'
      + ageLine(v, closeOf(v.day) + (v.closed ? ' · ' + REG_CLOSED : '')) + '</section>';
  }

  /* Movers: the job runs every 10 minutes in the session with a 30-minute bound (job_status
     "movers"), so a snapshot is late only past 30 minutes -- not the 15 of the minute feeds. */
  var MOVERS_LATE_S = 30 * 60;
  function moversView(m) {
    if (!m) return { ok: false, why: 'The movers read failed.' };
    /* R-IV.1601(c)5: the server marks movers degraded on age alone (older than 30 minutes, any
       session: services/read_only/stable.py get_movers), so outside the regular session the last list
       is shown, dimmed, with its date and age. In the session, degraded is still NO DATA. */
    var closed = m.market_session != null ? m.market_session !== 'regular' : regularClosed();
    if (m.degraded && !closed) return { ok: false, why: 'The movers feed reports itself degraded.' };
    var words = m.change_words || null;   /* build 20: whose change, from the vendor's quote time */
    var up = (m.gainers || []).filter(function (x) { return x && x.pct != null && Number.isFinite(Number(x.pct)); });
    var dn = (m.losers || []).filter(function (x) { return x && x.pct != null && Number.isFinite(Number(x.pct)); });
    if (!up.length && !dn.length) return { ok: false, why: 'No movers have been collected yet.' };
    var late = m.market_session === 'regular' && Number(m.data_age_seconds) > MOVERS_LATE_S;
    var hrs = Number(m.data_age_seconds) / 3600;
    var stale = m.degraded ? staleOf(m, (Number.isFinite(hrs) ? Math.round(hrs) + ' h old · ' : '') + REG_CLOSED + ', the last list')
      : m.flatline ? staleOf(m, 'the feed has stopped moving') : late ? staleOf(m, 'late during the session') : null;
    return { ok: true, up: up.slice(0, 3), dn: dn.slice(0, 3), age: ageOf(m.as_of), open: m.market_session === 'regular', stale: stale, words: words };
  }
  function moverLine(x) {
    var v = Number(x.pct);
    return '<div class="pv2-line"><span class="pv2-tk pv2-mono">' + esc(x.ticker) + '</span>'
      + '<span class="pv2-chg pv2-mono ' + upDown(v) + '">' + signed(v, 1) + '%</span>'
      + '<span class="pv2-note">' + esc(x.theme ? fixText(x.theme) : '') + '</span></div>';
  }
  function moversCard(v) {
    if (!v.ok) return noDataCard('MOVERS', v.why);
    var top = v.up[0] || v.dn[0];
    var tv = Number(top.pct);
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">MOVERS</span>'
      + '<span class="pv2-baseline"><span class="pv2-word pv2-mono ' + upDown(tv) + '">' + signed(tv, 1) + '%</span>'
      + '<span class="pv2-say">' + esc(top.ticker + (v.up[0] ? ', the biggest gainer' : ', the biggest loser') + (v.words ? ' ' + v.words : v.open ? ' today' : ' on the day')) + '</span></span></div>'
      + '<div class="pv2-rows">' + v.up.map(moverLine).join('') + v.dn.map(moverLine).join('') + '</div>'
      + ageLine(v, (v.age ? v.age + ' · ' : '') + 'whole market, price $2+ and volume 500k+' + (v.open ? '' : ' · ' + REG_CLOSED)) + '</section>';
  }

  function statusTone(st) {
    var s = String(st || '').toUpperCase();
    if (s.indexOf('DOMINANT') !== -1 || s.indexOf('STRONG') !== -1) return 'pv2-up';
    if (s.indexOf('EMERG') !== -1 || s.indexOf('IMPROV') !== -1) return 'pv2-teal';
    if (s.indexOf('FAD') !== -1 || s.indexOf('DETERIOR') !== -1 || s.indexOf('WEAK') !== -1) return 'pv2-down';
    return '';
  }
  function themesView(t) {
    if (!t) return { ok: false, why: 'The themes read failed.' };
    if (t.degraded) return { ok: false, why: 'The themes feed reports itself degraded.' };
    var rows = (t.themes || []).filter(function (x) { return x && x.theme; })
      .sort(function (a, b) { return (a.rank || 999) - (b.rank || 999); });
    if (!rows.length) return { ok: false, why: 'There is no theme snapshot.' };
    var day = fredDay(t.date) || 'an unknown day';
    var closed = regularClosed();   // R-IV.1601(c)4, as Breadth
    return { ok: true, rows: rows.slice(0, 5), count: t.count != null ? t.count : rows.length, day: t.date, closed: closed,
             stale: t.flatline && !closed ? 'as of ' + day + ' · the nightly ranking has stopped moving' : null };
  }
  function themesCard(v) {
    if (!v.ok) return noDataCard('THEMES', v.why);
    var top = v.rows[0];
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">THEMES</span>'
      + '<span class="pv2-word pv2-state ' + statusTone(top.status) + '">' + esc(fixText(top.theme).toUpperCase()) + '</span>'
      + '<span class="pv2-say">' + esc('leads ' + v.count + ' themes' + (top.status ? ', ' + fixText(top.status).toLowerCase() : '') + '.') + '</span></div>'
      + '<div class="pv2-rows">' + v.rows.map(function (x) {
        var d = x.score_1d_delta == null ? null : Number(x.score_1d_delta);
        return '<div class="pv2-line"><span class="pv2-note">' + esc((x.rank != null ? x.rank + '. ' : '') + fixText(x.theme)) + '</span>'
          + '<span class="pv2-mono pv2-small ' + statusTone(x.status) + '">' + esc(fixText(x.status || '')) + '</span>'
          + '<span class="pv2-mono pv2-tk">' + (x.score != null ? Math.round(Number(x.score)) : '—') + '</span>'
          + '<span class="pv2-mono pv2-small ' + (d == null ? '' : upDown(d)) + '">' + (d == null || !Number.isFinite(d) ? '·' : signed(d, 1)) + '</span></div>';
      }).join('') + '</div>'
      + ageLine(v, 'nightly ranking, ' + closeOf(v.day) + (v.closed ? ' · ' + REG_CLOSED : '') + ' · score out of 100, change since the night before') + '</section>';
  }

  /* ── Levels (piece 6, R-IV.1566(e)6) ──────────────────────────────────────────────────────
     PYTHIA's market-profile levels from /api/board/levels/{ticker}, the read the desktop's
     Kairos "L" evidence makes (no sign-in), for the index strip's six ETFs. Price is the index
     strip's own last price (`extra`, the spot its day % is computed from). Where price sits is
     a plain comparison, nothing more: above VAH is ABOVE VALUE, below VAL is BELOW VALUE,
     otherwise IN VALUE. The levels move on PYTHIA's Pine events, not on this page's clock, so
     they are read at most every 4 minutes (the desktop's LEVEL_TTL_MS), three at a time, and
     each row says when its levels were set. The prior day's high and low have no route yet. */
  var LEVEL_TICKERS = ['SPY', 'QQQ', 'IWM', 'DIA', 'SMH', 'RSP'];
  var LEVEL_TTL_MS = 4 * 60 * 1000;
  var levelsAt = 0;
  function readLevels() {
    var out = {};
    var batch = function (list) {
      return Promise.all(list.map(function (tk) {
        return settle(getJson('/api/board/levels/' + encodeURIComponent(tk))).then(function (d) { out[tk] = d; });
      }));
    };
    return batch(LEVEL_TICKERS.slice(0, 3)).then(function () { return batch(LEVEL_TICKERS.slice(3)); })
      .then(function () { return out; });
  }
  function num(v) { var n = v == null ? NaN : Number(v); return Number.isFinite(n) ? n : null; }
  function setAt(iso) {
    var t = Date.parse(isoUtc(iso));
    if (!Number.isFinite(t)) return '';
    var d = new Date(t);
    var today = ET_DAY.format(d) === ET_DAY.format(new Date());
    return 'set ' + (today ? '' : ET_DAY.format(d) + ' ') + ET_HM.format(d) + ' ET';
  }
  var WHERE_TONE = { 'ABOVE VALUE': '#7CFF6B', 'BELOW VALUE': '#ff5c33', 'IN VALUE': '#e2e8f0' };
  function levelRow(tk, d, ix) {
    if (!d) return { tk: tk, ok: false, why: 'the levels read failed' };
    if (!d.available || !d.levels) return { tk: tk, ok: false, why: 'no PYTHIA levels stored' };
    if (d.degraded) return { tk: tk, ok: false, why: 'PYTHIA reports these levels degraded' };
    var L = d.levels;
    var vah = num(L.vah), val = num(L.val);
    if (vah == null || val == null) return { tk: tk, ok: false, why: 'no value area stored' };
    var row = ix && (ix.indices || []).filter(function (r) { return r.symbol === tk; })[0];
    var bad = ix && (ix.incoherent || []).indexOf(tk) !== -1;
    var price = row && !bad ? num(row.extra) : null;
    return { tk: tk, ok: true, vah: vah, val: val, poc: num(L.poc), ibh: num(L.ib_high), ibl: num(L.ib_low), price: price,
             where: price == null ? null : price > vah ? 'ABOVE VALUE' : price < val ? 'BELOW VALUE' : 'IN VALUE',
             set: setAt(d.as_of) };
  }
  function levelsView(lv, ix) {
    if (!lv) return { ok: false, why: 'Loading' };
    var rows = LEVEL_TICKERS.map(function (tk) { return levelRow(tk, lv[tk], ix); });
    if (!rows.some(function (r) { return r.ok; })) return { ok: false, why: 'No PYTHIA levels could be read.' };
    var stale = ix && ix.flatline ? staleOf(ix, 'prices: the feed has stopped moving')
      : staleInSession(ix) ? staleOf(ix, 'prices late during the session') : null;
    return { ok: true, rows: rows, age: ix ? 'prices ' + (ageOf(ix.as_of) || 'age not known') : 'no prices', stale: stale };
  }
  function ladder(r) {
    var pts = [r.val, r.vah, r.poc, r.ibl, r.ibh, r.price].filter(function (v) { return v != null; });
    var lo = Math.min.apply(null, pts), hi = Math.max.apply(null, pts);
    var pad = (hi - lo) * 0.08 || 0.5;
    lo -= pad; hi += pad;
    var x = function (v) { return ((v - lo) / (hi - lo) * 100).toFixed(1); };
    return '<span class="pv2-ladder" role="img" aria-label="' + esc(r.tk + ': value area ' + r.val.toFixed(2) + ' to ' + r.vah.toFixed(2)
        + (r.price != null ? ', price ' + r.price.toFixed(2) : '')) + '">'
      + (r.ibl != null && r.ibh != null ? '<i class="pv2-ib" style="left:' + x(r.ibl) + '%;width:' + (x(r.ibh) - x(r.ibl)).toFixed(1) + '%"></i>' : '')
      + '<i class="pv2-va" style="left:' + x(r.val) + '%;width:' + (x(r.vah) - x(r.val)).toFixed(1) + '%"></i>'
      + (r.poc != null ? '<i class="pv2-poc" style="left:' + x(r.poc) + '%"></i>' : '')
      + (r.price != null ? '<b style="left:' + x(r.price) + '%;background:' + WHERE_TONE[r.where] + '"></b>' : '')
      + '</span>';
  }
  function levelsCard(v) {
    if (!v.ok) return v.why === 'Loading' ? '' : noDataCard('PYTHIA LEVELS', v.why);
    var spy = v.rows[0];
    var head = spy.ok && spy.where
      ? '<span class="pv2-baseline"><span class="pv2-word pv2-state" style="color:' + WHERE_TONE[spy.where] + '">' + spy.where + '</span>'
        + '<span class="pv2-say pv2-mono">SPY ' + spy.price.toFixed(2) + '</span></span>'
      : '<span class="pv2-say">SPY: ' + esc(spy.ok ? 'no trustworthy price to place against its levels' : spy.why) + '.</span>';
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">PYTHIA LEVELS</span>' + head
      + '<span class="pv2-say">Where price sits against each value area: shaded VAL to VAH, the line is POC, the thin bar the opening range.</span></div>'
      + '<div class="pv2-rows">' + v.rows.map(function (r) {
        if (!r.ok) {
          return '<div class="pv2-lv"><span class="pv2-split"><span class="pv2-tk pv2-mono">' + r.tk + '</span>'
            + '<span class="pv2-small">' + esc(r.why) + '</span></span></div>';
        }
        return '<div class="pv2-lv"><span class="pv2-split"><span class="pv2-tk pv2-mono">' + r.tk + '</span>'
          + '<span class="pv2-mono pv2-small" style="color:' + (r.where ? WHERE_TONE[r.where] : '#70829d') + '">'
          + esc(r.where ? r.where.toLowerCase() + ' · ' + r.price.toFixed(2) : 'no price') + '</span></span>'
          + ladder(r)
          + '<span class="pv2-small pv2-mono">' + esc('VAL ' + r.val.toFixed(2) + (r.poc != null ? ' · POC ' + r.poc.toFixed(2) : '')
            + ' · VAH ' + r.vah.toFixed(2) + (r.set ? ' · ' + r.set : '')) + '</span></div>';
      }).join('') + '</div>'
      + ageLine(v, v.age + ' · levels from PYTHIA\'s last event per ticker') + '</section>';
  }
  /* ── Prior day high and low (build 9, R-IV.1587(c)) ─────────────────────────────────────────
     /api/board/prior-day/{ticker} (signed in): the prior session's high and low from the stable
     engine's nightly daily bars, behind the market calendar's guard. A bar that is not the prior
     session comes back `degraded` with its own date: shown, dimmed, with that date. Price is the
     index strip's own, as on the levels card above. Read at most every 10 minutes. */
  var PRIOR_TTL_MS = 10 * 60 * 1000;
  var priorAt = 0;
  var RANGE_TONE = { ABOVE: '#7CFF6B', BELOW: '#ff5c33', INSIDE: '#e2e8f0' };
  function readPriorDay() {
    var out = {};
    return Promise.all(LEVEL_TICKERS.map(function (tk) {
      return settleWhy(getJson('/api/board/prior-day/' + encodeURIComponent(tk))).then(function (r) { out[tk] = r; });
    })).then(function () { return out; });
  }
  function priorRow(tk, res, ix) {
    var d = res && res.data;
    if (!d) return { tk: tk, ok: false, why: 'the read failed' };
    var hi = num(d.high), lo = num(d.low);
    if (!d.available || hi == null || lo == null) return { tk: tk, ok: false, why: 'no daily bar stored' };
    var row = ix && (ix.indices || []).filter(function (r) { return r.symbol === tk; })[0];
    var bad = ix && (ix.incoherent || []).indexOf(tk) !== -1;
    var price = row && !bad ? num(row.extra) : null;
    return { tk: tk, ok: true, hi: hi, lo: lo, price: price, old: !!d.degraded, session: d.session,
             where: price == null ? null : price > hi ? 'ABOVE' : price < lo ? 'BELOW' : 'INSIDE' };
  }
  function priorView(pd, ix) {
    if (!pd) return { ok: false, why: 'Loading' };
    if (LEVEL_TICKERS.some(function (tk) { return pd[tk] && pd[tk].status === 401; })) return { ok: false, signin: true };
    var rows = LEVEL_TICKERS.map(function (tk) { return priorRow(tk, pd[tk], ix); });
    if (!rows.some(function (r) { return r.ok; })) return { ok: false, why: 'No prior-day bars could be read.' };
    var lead = rows[0].ok ? rows[0] : rows.filter(function (r) { return r.ok; })[0];
    var stale = lead.old ? 'newest stored bar ' + dayName(lead.session) + ', the prior session not stored yet' : null;
    return { ok: true, rows: rows, lead: lead, stale: stale,
             age: 'prior session ' + dayName(lead.session) + (ix ? ' · prices ' + (ageOf(ix.as_of) || 'age not known') : '') };
  }
  function priorDayCard(v) {
    if (v.signin) return signInCard('PRIOR DAY HIGH AND LOW');
    if (!v.ok) return v.why === 'Loading' ? '' : noDataCard('PRIOR DAY HIGH AND LOW', v.why);
    var L = v.lead;
    var head = L.where
      ? '<span class="pv2-baseline"><span class="pv2-word pv2-state" style="color:' + RANGE_TONE[L.where] + '">' + L.where + '</span>'
        + '<span class="pv2-say pv2-mono">' + esc(L.tk + ' ' + L.price.toFixed(2)) + '</span></span>'
      : '<span class="pv2-say">' + esc(L.tk + ': no trustworthy price to place against its prior range') + '.</span>';
    return cardOpen(v) + '<div class="pv2-stack"><span class="pv2-label pv2-mono">PRIOR DAY HIGH AND LOW</span>' + head
      + '<span class="pv2-say">Price against the prior session\'s range: above its high, inside it, or below its low.</span></div>'
      + '<div class="pv2-rows">' + v.rows.map(function (r) {
        if (!r.ok) {
          return '<div class="pv2-lv"><span class="pv2-split"><span class="pv2-tk pv2-mono">' + r.tk + '</span>'
            + '<span class="pv2-small">' + esc(r.why) + '</span></span></div>';
        }
        return '<div class="pv2-lv"><span class="pv2-split"><span class="pv2-tk pv2-mono">' + r.tk + '</span>'
          + '<span class="pv2-mono pv2-small" style="color:' + (r.where ? RANGE_TONE[r.where] : '#70829d') + '">'
          + esc(r.where ? r.where.toLowerCase() + ' · ' + r.price.toFixed(2) : 'no price') + '</span></span>'
          + '<span class="pv2-small pv2-mono">' + esc('H ' + r.hi.toFixed(2) + ' · L ' + r.lo.toFixed(2)
            + (r.old ? ' · from ' + dayName(r.session) : '')) + '</span></div>';
      }).join('') + '</div>'
      + ageLine(v, v.age) + '</section>';
  }

  /* ── Next (piece 7, R-IV.1566(e)7): the next 10 sessions, and nothing of the Plan ─────────────
     /api/event-strip, the desktop's own B4 Event Strip read (signed in: it also reads the book).
     The phone draws the MARKET's calendar only: the macro events, the earnings reporting each
     session, and the next monthly OpEx. The book's expiries (kind "book") and the "yours" marks
     are left out, and so are the "yours" earnings chips: the strip ranks held names first, so the
     chips that remain are put in alphabetical order, which says nothing about what is held. The
     strip's macro calendar is cached 30 minutes on the server; the phone reads it at most every
     10 minutes. */
  var NEXT_TTL_MS = 10 * 60 * 1000;
  var nextAt = 0;
  var EVENT_TONE = { top: '#f5a524', macro: '#e2e8f0' };
  function dayName(iso) {
    var d = new Date(iso + 'T12:00:00Z');          // a session date: noon UTC is that day in New York
    return Number.isFinite(d.getTime()) ? ET_DAY.format(d).replace(',', '') : iso;
  }
  function nextView(res) {
    if (!res) return { ok: false, why: 'Loading' };
    if (res.status === 401) return { ok: false, signin: true };
    var s = res.data;
    if (!s) return { ok: false, why: 'The calendar read failed.' };
    if (s.error || !Array.isArray(s.days) || !s.days.length) return { ok: false, why: 'The calendar read failed on the server.' };
    var deg = (s.degraded || []).map(String);
    var days = s.days.map(function (d) {
      var ev = (d.events || []).filter(function (e) { return e && (e.kind === 'top' || e.kind === 'macro') && e.k; });
      var chips = (d.earn_chips || []).filter(function (c) { return c && c.t && !c.yours; })
        .map(function (c) { return { t: String(c.t), timing: c.timing || '', implied: num(c.implied) }; })
        .sort(function (a, b) { return a.t < b.t ? -1 : a.t > b.t ? 1 : 0; });
      return { iso: d.iso, name: dayName(d.iso), events: ev, earn: Number(d.earn) || 0, chips: chips };
    });
    var lead = null;
    days.forEach(function (d, i) {
      d.events.forEach(function (e) {
        if (!lead || (e.kind === 'top' && lead.kind !== 'top')) lead = { k: e.k, kind: e.kind, day: d, ix: i };
      });
    });
    return { ok: true, days: days, lead: lead,
             macroGone: deg.some(function (x) { return x.indexOf('economic calendar') === 0; }),
             earnGone: deg.some(function (x) { return x.indexOf('earnings_calendar') === 0; }),
             feedEmpty: !!s.earn_feed_empty,
             opex: s.next_opex_date ? dayName(s.next_opex_date) : null, age: ageOf(s.as_of) };
  }
  function sessionsAway(ix) { return ix === 0 ? 'the first of the ten' : ix + ' session' + (ix === 1 ? '' : 's') + ' away'; }
  /* The ten sessions as ten columns: a dot per macro event (amber for the FOMC decision), and a
     bar for how many companies report that day. */
  function strip10(v) {
    var maxE = Math.max.apply(null, v.days.map(function (d) { return d.earn; }).concat([1]));
    return '<span class="pv2-ten" role="img" aria-label="' + esc('Next ' + v.days.length + ' sessions: '
        + v.days.map(function (d) { return d.name + ' ' + d.events.length + ' events, ' + d.earn + ' reporting'; }).join('; ')) + '">'
      + v.days.map(function (d) {
        return '<span class="pv2-ten-col"><span class="pv2-ten-dots">' + d.events.slice(0, 3).map(function (e) {
            return '<i style="background:' + EVENT_TONE[e.kind] + '"></i>';
          }).join('') + '</span>'
          + '<span class="pv2-ten-bar"><b style="height:' + Math.round(d.earn / maxE * 100) + '%"></b></span>'
          + '<span class="pv2-ten-dow pv2-mono">' + esc(d.name.slice(0, 2)) + '</span></span>';
      }).join('') + '</span>';
  }
  function nextCard(v) {
    if (v.signin) return signInCard('NEXT TEN SESSIONS');
    if (!v.ok) return v.why === 'Loading' ? '' : noDataCard('NEXT TEN SESSIONS', v.why);
    var head = v.lead
      ? '<span class="pv2-baseline"><span class="pv2-word pv2-orbit" style="color:' + EVENT_TONE[v.lead.kind] + '">' + esc(v.lead.k) + '</span>'
        + '<span class="pv2-say pv2-mono">' + esc(v.lead.day.name) + '</span></span>'
        + '<span class="pv2-say">' + esc((v.lead.kind === 'top' ? 'The Fed decides, ' : 'The next report, ') + sessionsAway(v.lead.ix) + '.') + '</span>'
      : '<span class="pv2-say">' + esc(v.macroGone ? 'The macro calendar did not answer.' : 'No macro report in the next ' + v.days.length + ' sessions.') + '</span>';
    var chips = [];
    if (v.opex) chips.push('<span class="pv2-chip pv2-mono">OpEx ' + esc(v.opex) + '</span>');
    if (v.feedEmpty) chips.push('<span class="pv2-chip pv2-chip-warn pv2-mono">earnings feed empty</span>');
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">NEXT TEN SESSIONS</span>' + head + '</div>'
      + strip10(v)
      + (chips.length ? '<span class="pv2-chips">' + chips.join('') + '</span>' : '')
      + '<span class="pv2-age pv2-mono">' + esc((v.age || 'age not known') + ' · dots: reports, bars: companies reporting') + '</span></section>';
  }
  function dayCard(v) {
    if (!v.ok) return '';
    return '<section class="pv2-card pv2-fit"><div class="pv2-stack"><span class="pv2-label pv2-mono">DAY BY DAY</span></div>'
      + '<div class="pv2-rows">' + v.days.map(function (d) {
        var ev = d.events.map(function (e) { return '<span style="color:' + EVENT_TONE[e.kind] + '">' + esc(e.k) + '</span>'; }).join(' · ');
        var earn = v.earnGone ? 'earnings not read'
          : d.earn ? d.earn + ' reporting' + (d.chips.length ? ': ' + d.chips.map(function (c) {
              return c.t + (c.timing ? ' ' + c.timing : '') + (c.implied != null ? ' ±' + c.implied.toFixed(1) + '%' : '');
            }).join(', ') : '') : '';
        return '<div class="pv2-day"><span class="pv2-when pv2-mono">' + esc(d.name) + '</span><span class="pv2-stack">'
          + (ev ? '<span class="pv2-day-ev">' + ev + '</span>' : '')
          + (earn ? '<span class="pv2-small pv2-mono">' + esc(earn) + '</span>' : '')
          + (!ev && !earn ? '<span class="pv2-small">nothing scheduled</span>' : '')
          + '</span></div>';
      }).join('') + '</div></section>';
  }
  /* Home's "What's Next": the first two sessions that carry a macro report. */
  function homeNext(v) {
    if (v.signin) return '<span class="pv2-say">Sign in to the hub to see the calendar.</span>';
    if (!v.ok) return v.why === 'Loading' ? LOADING : '<span class="pv2-word pv2-state pv2-nodata">NO DATA</span><span class="pv2-say">' + esc(v.why) + '</span>';
    var rows = v.days.filter(function (d) { return d.events.length; }).slice(0, 2);
    if (!rows.length) return '<span class="pv2-say">' + esc(v.macroGone ? 'The macro calendar did not answer.' : 'No macro report in the next ' + v.days.length + ' sessions.') + '</span>';
    return rows.map(function (d) {
      var top = d.events.some(function (e) { return e.kind === 'top'; });
      return nextRow(esc(d.name), esc(d.events.map(function (e) { return e.k; }).join(' · ')), top ? EVENT_TONE.top : EVENT_TONE.macro);
    }).join('') + (v.opex ? '<span class="pv2-age pv2-mono">' + esc('OpEx ' + v.opex) + '</span>' : '');
  }

  /* Home's "The Market" answer: the regime word or NO DATA, then what is current. */
  function homeMarket(rv, iv, sv) {
    var chips = [];
    if (iv.ok) chips.push('<span class="pv2-chip pv2-mono ' + upDown(iv.spy) + '">SPY ' + signed(iv.spy, 2) + '%'
      + (iv.day ? ' ' + esc(iv.day) : '') + '</span>');
    if (sv.ok) chips.push('<span class="pv2-chip pv2-mono">' + sv.beating + ' of ' + sv.rows.length + ' sectors beat SPY</span>');
    return (rv.ok
        ? '<span class="pv2-word pv2-orbit' + (rv.stale ? ' pv2-dimmed' : '') + '" style="color:' + rv.color + '">' + esc(rv.word) + '</span>'
          + (rv.row ? '<span class="pv2-say">' + esc(ma200Line(rv.row, rv.settledDay)) + '</span>' : '') + settleLines(rv)
        : '<span class="pv2-word pv2-state pv2-nodata">NO DATA</span><span class="pv2-say">' + esc(rv.why) + '</span>')
      + (chips.length ? '<span class="pv2-chips">' + chips.join('') + '</span>' : '')
      + (rv.ok && rv.stale ? '<span class="pv2-age pv2-mono pv2-staleage">' + esc('regime ' + rv.stale) + '</span>'
        : '<span class="pv2-age pv2-mono">' + esc(rv.ok ? (rv.age ? 'regime as of the ' + rv.age : '') :(iv.ok ? 'prices ' + iv.age : '')) + '</span>');
  }

  /* ── Build 32 (R-IV.1635(f)2): Home from ONE read, /api/phone/home ──────────────────────────
     The same three answers and the same classes as before (no change of look, R-IV.1635(i));
     every word comes from the server's Home read, which copies each value from the handler that
     serves its screen, so Home cannot disagree with the screens. */
  var HOME_KEY = 'pv2-home-v1', HOME_DIM_MS = 15 * 60 * 1000, HOME_EVERY_MS = 15000;
  var home = { data: null, cached: false, busy: false };
  function homeCacheGet() {
    try { var o = JSON.parse(localStorage.getItem(HOME_KEY) || 'null'); return o && o.calls ? o : null; }
    catch (e) { return null; }
  }
  function homeCachePut(d) { try { localStorage.setItem(HOME_KEY, JSON.stringify(d)); } catch (e) {} }
  function homeAgeMs(d) { var t = Date.parse(isoUtc(d && d.built_at)); return Number.isFinite(t) ? Date.now() - t : null; }
  function hNoData(c) {
    return '<span class="pv2-word pv2-state pv2-nodata">NO DATA</span><span class="pv2-say">'
      + esc((c && c.reason) || 'No reading.') + '</span>';
  }
  function hChip(t, cls) { return '<span class="pv2-chip pv2-mono' + (cls ? ' ' + cls : '') + '">' + esc(t) + '</span>'; }
  function hLive(c) { return !!c && (c.state === 'ok' || c.state === 'stale' || c.state === 'closed'); }
  function homeMarketH(d) {
    var c = d.calls.regime || {}, chips = [];
    var spx = (d.tiles || [])[0] || {};
    if (hLive(spx) && spx.pct != null) {
      chips.push(hChip(String(spx.symbol || 'S&P').replace(/=F$/, '') + ' ' + signed(Number(spx.pct), 2) + '%', upDown(Number(spx.pct))));
    }
    var sec = (d.tape || {}).sectors || {};
    if (sec.state === 'ok') chips.push(hChip(sec.beating + ' of ' + sec.of + ' sectors beat SPY'));
    var key = c.key || '';
    var color = RS_LIME.indexOf(key) !== -1 ? '#7CFF6B' : RS_VERMILION.indexOf(key) !== -1 ? '#ff5c33' : '#8b98ad';
    return (hLive(c)
        ? '<span class="pv2-word pv2-orbit' + (c.state === 'stale' ? ' pv2-dimmed' : '') + '" style="color:' + color + '">' + esc(c.word) + '</span>'
          + (c.fact && c.fact.words ? '<span class="pv2-say">' + esc(fixText(c.fact.words)) + '.</span>' : '')
          + (c.settled ? '<span class="pv2-say pv2-settled">' + esc('Settled through ' + (dayWords(c.settled) || c.settled) + '.') + '</span>' : '')
        : hNoData(c))
      + (chips.length ? '<span class="pv2-chips">' + chips.join('') + '</span>' : '');
  }
  function homeFearH(d) {
    var p = d.calls.premium || {}, cr = d.calls.crowd || {}, chips = [];
    if (!hLive(p)) return hNoData(p);
    if (hLive(cr) && cr.word) chips.push(hChip('Crowd: ' + String(cr.word).toLowerCase()));
    var n = p.number != null ? Number(p.number) : null;
    return '<span class="pv2-word pv2-orbit" style="color:' + (LEAN_HEX[p.lean] || LEAN_HEX.neutral) + '">' + esc(fixText(p.word)) + '</span>'
      + (n != null && Number.isFinite(n) ? '<span class="pv2-say">' + esc('Implied ' + (n < 0 ? 'under' : 'over') + ' realized by '
        + Math.abs(n).toFixed(1) + ' points on average.') + '</span>' : '')
      + (chips.length ? '<span class="pv2-chips">' + chips.join('') + '</span>' : '');
  }
  function homeNextH(d) {
    var n = d.next || {}, rows = [];
    if (n.today && n.today.words) rows.push(nextRow('TODAY', esc(n.today.words), EVENT_TONE.top));
    [n.macro, n.fed].forEach(function (e, i) {
      if (!e || e.state !== 'ok') return;
      if (i === 1 && n.macro && n.macro.date === e.date && n.macro.label === e.label) return;
      rows.push(nextRow(esc(dayWords(e.date) || e.date), esc(e.label), /^FOMC/.test(e.label) ? EVENT_TONE.top : EVENT_TONE.macro));
    });
    if (!rows.length) rows.push('<span class="pv2-say">No macro report on the calendar.</span>');
    var ox = n.opex && n.opex.state === 'ok' ? 'OpEx ' + (dayWords(n.opex.date) || n.opex.date)
      + (n.opex.days != null ? ', ' + n.opex.days + ' day' + (n.opex.days === 1 ? '' : 's') : '') : '';
    return rows.join('') + (ox ? '<span class="pv2-age pv2-mono">' + esc(ox) + '</span>' : '');
  }
  function paintHome(d, cached) {
    if (!root || !d || !d.calls) return;
    home.data = d; home.cached = !!cached;
    var age = homeAgeMs(d), dim = age != null && age > HOME_DIM_MS;
    var words = ageOf(d.built_at);
    var tag = words ? '<span class="pv2-age pv2-mono' + (dim ? ' pv2-staleage' : '') + '">'
      + esc((cached ? 'saved copy, ' : '') + words) + '</span>' : '';
    [['market', homeMarketH], ['fear', homeFearH], ['next', homeNextH]].forEach(function (x, i) {
      var el = root.querySelector('[data-pv2-home="' + x[0] + '"]');
      if (!el) return;
      el.innerHTML = x[1](d) + (i === 0 || dim ? tag : '');     // one age line, on every answer only when old
      el.classList.toggle('pv2-dimmed', dim);
    });
    if (!window.pv2HomeDrawnAt) {
      window.pv2HomeDrawnAt = performance.now();
      setTimeout(startScreens, 2000);            // the other screens: two seconds after Home
    }
  }
  function readHome() {
    if (MOCK || home.busy || document.hidden || !document.documentElement.classList.contains('pv2-on')) return;
    home.busy = true;
    fetch('/api/phone/home', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        home.busy = false;
        if (d && d.state === 'ok' && d.calls) {
          homeCachePut(d);
          paintHome(d, false);
          if (!window.pv2HomeFreshAt) window.pv2HomeFreshAt = performance.now();
        } else if (!home.data) {
          startScreens();                         // warming, or an older hub: the screens' own reads draw Home
        }
      }, function () { home.busy = false; if (!home.data) startScreens(); });
  }
  var screensOn = false;
  function startScreens() {
    if (screensOn || MOCK) return;
    screensOn = true;
    var tries = 0;
    (function go() {
      /* The screens word some reads with the desktop's own rules (window.__v2), which load deferred. */
      if (!window.__v2 && tries++ < 50) { setTimeout(go, 100); return; }
      refresh();
      setInterval(refresh, 60000);
    })();
  }

  var live = { strat: null, ix: null, div: null, tide: null, radar: { data: null, status: 0 }, yc: null, fx: null,
               fear: null, crowd: null, breadth: null, movers: null, themes: null, levels: null, next: null, prior: null,
               ol: null };
  function paintMarket() {
    var rv = regimeView(live.strat, live.ix), iv = indexView(live.ix), sv = sectorView(live.div, live.ix);
    var scr = root.querySelector('.pv2-screen[data-pv2-n="1"]');
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', regimeCard(rv) + withOl(indexCard(iv), live.ol) + sectorCard(sv));
    if (!home.data) root.querySelector('[data-pv2-home="market"]').innerHTML = homeMarket(rv, iv, sv) + olBlock(live.ol, true);
  }
  function paintFlow() {
    var scr = root.querySelector('.pv2-screen[data-pv2-n="2"]');
    var rv = radarView(live.radar, live.tide && live.tide.market_session);
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', tideCard(tideCardView(live.tide)) + unusualCard(rv) + sectorFlowCard(rv));
  }
  function paintFear() {
    var fv = fearView(live.fear), cv = crowdView(live.crowd);
    var scr = root.querySelector('.pv2-screen[data-pv2-n="3"]');
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', fearCard(fv) + crowdCard(cv));
    if (!home.data) root.querySelector('[data-pv2-home="fear"]').innerHTML = homeFear(fv, cv);
  }
  function paintBreadth() {
    var scr = root.querySelector('.pv2-screen[data-pv2-n="4"]');
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', breadthCard(breadthView(live.breadth)) + moversCard(moversView(live.movers))
      + themesCard(themesView(live.themes)));
  }
  function paintNext() {
    var v = nextView(live.next);
    var html = nextCard(v);
    if (!home.data) root.querySelector('[data-pv2-home="next"]').innerHTML = homeNext(v);
    if (!html) return;                      // not read yet: keep "Loading"
    var scr = root.querySelector('.pv2-screen[data-pv2-n="5"]');
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', html + dayCard(v));
  }
  function paintLevels() {
    var scr = root.querySelector('.pv2-screen[data-pv2-n="6"]');
    var html = levelsCard(levelsView(live.levels, live.ix));
    if (!html) return;                      // levels not read yet: keep "Loading"
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', html + priorDayCard(priorView(live.prior, live.ix)));
  }
  function paintBackdrop() {
    var scr = root.querySelector('.pv2-screen[data-pv2-n="7"]');
    var closed = !!(live.fx && live.fx.market_session != null && live.fx.market_session !== 'regular');
    scr.querySelectorAll('.pv2-card').forEach(function (c) { c.remove(); });
    scr.insertAdjacentHTML('beforeend', yieldsCard(yieldsView(live.yc, closed)) + curveCard(curveView(live.yc))
      + fxCard(fxView(live.fx)) + riverCard());
  }
  /* EACH SCREEN PAINTS WHEN ITS OWN READS ARRIVE. Waiting for every read before painting any
     let one slow vendor read hold all screens at "Loading" (seen live after the piece 4 push). */
  function refresh() {
    if (MOCK || document.hidden || !document.documentElement.classList.contains('pv2-on')) return;
    var R = function (u) { return settle(getJson(u)); };
    var ix = R('/api/stable/index-strip');
    Promise.all([R('/api/stable/regime-strategy'), ix, R('/api/stable/sector-divergence?window=1d'),
                 settleWhy(getJson('/api/stable/overnight-line')),
                 settleWhy(getJson('/api/stable/world-indexes'))]).then(function (r) {
      live.strat = r[0]; live.ix = r[1]; live.div = r[2];
      /* build 25: a failed read keeps why, so the line can say NO READING instead of vanishing */
      live.ol = r[3].data || { failed: r[3].status ? 'the hub answered ' + r[3].status : 'the hub did not answer' };
      live.wl = r[4].data || { failed: r[4].status ? 'the hub answered ' + r[4].status : 'the hub did not answer' };
      paintMarket();
      if (live.levels) paintLevels();       // the prices move every minute; the levels do not
    });
    /* levelsAt starts at 0, so the first refresh reads. The 5 s slack: the minute timer fires a few ms
       short of four minutes after the read it is measured from, which would push every read to five. */
    if (Date.now() - priorAt >= PRIOR_TTL_MS - 5000) {   // same 5 s slack as the levels read
      priorAt = Date.now();
      readPriorDay().then(function (r) { live.prior = r; if (live.levels) paintLevels(); });
    }
    if (Date.now() - levelsAt >= LEVEL_TTL_MS - 5000) {
      levelsAt = Date.now();
      Promise.all([readLevels(), ix]).then(function (r) {
        live.levels = r[0];
        live.ix = r[1] || live.ix;
        paintLevels();
      });
    }
    Promise.all([R('/api/board/tide'), settleWhy(getJson('/api/flow/radar'))]).then(function (r) {
      live.tide = r[0]; live.radar = r[1];
      paintFlow();
    });
    /* R-IV.1601(c)3-5: Fear, Crowd, Breadth and Themes say "Regular session closed" from the index
       strip's session (regularClosed), so they paint only once the strip read has settled, as the
       Levels screen already does. Painted first, they kept the in-session words (seen live 12-06
       22:30Z: Breadth and Themes said "has stopped moving" while Fear, painted later, was right).
       The strip is a stored read with no vendor call, so the wait is short. */
    Promise.all([R('/api/fear-price'), R('/api/crowd'), ix]).then(function (r) {
      live.fear = r[0]; live.crowd = r[1]; live.ix = r[2] || live.ix;
      paintFear();
    });
    Promise.all([R('/api/stable/regime'), R('/api/stable/movers'), R('/api/stable/themes'), ix]).then(function (r) {
      live.breadth = r[0]; live.movers = r[1]; live.themes = r[2]; live.ix = r[3] || live.ix;
      paintBreadth();
    });
    if (Date.now() - nextAt >= NEXT_TTL_MS - 5000) {   // same 5 s slack as the levels read
      nextAt = Date.now();
      settleWhy(getJson('/api/event-strip')).then(function (res) { live.next = res; paintNext(); });
    }
    Promise.all([R('/api/yield-curve'), R('/api/stable/fx')]).then(function (r) {
      live.yc = r[0]; live.fx = r[1];
      paintBackdrop();
    });
  }

  /* R-IV.1584(b)'s pin check moved into v2.html's own inline block (R-IV.1597(b)3), so it runs
     before this script and on every load, including a page restored from memory. */

  /* ── Behaviour ───────────────────────────────────────────────────────── */
  var root = null;
  var track, dotsBox;
  var index = 0;
  var width = 0;
  var frame = 0;
  var madeInert = [];

  function mark(i) {
    index = Math.max(0, Math.min(SCREENS.length - 1, i));
    if (index > 0) startScreens();             // a screen swiped to before its two seconds
    var d = dotsBox.querySelectorAll('i');
    for (var k = 0; k < d.length; k++) d[k].className = k === index ? 'on' : '';
    dotsBox.querySelector('.pv2-more').hidden = index !== 0;
    dotsBox.setAttribute('aria-label', index === 0
      ? 'Home. Swipe left for ' + (SCREENS.length - 1) + ' more screens'
      : 'Screen ' + index + ' of ' + (SCREENS.length - 1) + ': ' + SCREENS[index]);
  }

  function go(i, smooth) {
    var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    track.scrollTo({ left: i * track.clientWidth, behavior: smooth && !calm ? 'smooth' : 'auto' });
    mark(i);
  }

  /* Keep each screen's own pill in view in its own row. */
  function centrePills() {
    root.querySelectorAll('.pv2-pills').forEach(function (row) {
      var on = row.querySelector('[aria-current="true"]');
      if (on) row.scrollLeft = on.offsetLeft - (row.clientWidth - on.offsetWidth) / 2;
    });
  }

  function realign() {
    if (track.clientWidth && track.clientWidth !== width) {
      width = track.clientWidth;
      go(index, false);
      centrePills();
    }
  }

  function build() {
    root = document.createElement('div');
    root.id = 'pv2';
    root.setAttribute('aria-label', MOCK ? 'Phone screens, sample figures' : 'Phone screens');
    root.innerHTML = shell();
    document.body.appendChild(root);

    track = root.querySelector('.pv2-track');
    dotsBox = root.querySelector('.pv2-dots');

    track.addEventListener('scroll', function () {
      if (frame) return;
      frame = requestAnimationFrame(function () {
        frame = 0;
        if (track.clientWidth) mark(Math.round(track.scrollLeft / track.clientWidth));
      });
    }, { passive: true });

    root.addEventListener('click', function (e) {
      if (e.target.closest('.pv2-reload')) {
        if (typeof window.pv2FreshReload === 'function') window.pv2FreshReload();
        else location.replace('/app?fresh=' + Date.now().toString(36));
        return;
      }
      var el = e.target.closest('[data-pv2-go], [data-pv2-book]');
      if (!el) return;
      if (el.hasAttribute('data-pv2-go')) go(Number(el.getAttribute('data-pv2-go')), true);
      else location.hash = '#positions';   // the page's own Positions panel opens on this address
    });

    window.addEventListener('resize', function () {
      if (document.documentElement.classList.contains('pv2-on')) realign();
    });

    /* The Positions panel covers this view while open (the stylesheet hides #pv2 under
       html.pp-open); when it closes, put the screen back where it was. */
    new MutationObserver(function () {
      if (!document.documentElement.classList.contains('pp-open')) { width = 0; realign(); }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

    if (!MOCK) {
      setInterval(function () { if (!document.hidden) readHome(); }, HOME_EVERY_MS);
      document.addEventListener('visibilitychange', function () {
        if (document.hidden) return;
        readHome();
        if (screensOn) refresh();
      });
    }

    mark(0);
  }

  /* Narrow: cover the page. Wider (a rotated phone, a resized window): hand it back untouched. */
  function sync() {
    if (NARROW.matches) {
      if (!root) build();
      document.documentElement.classList.add('pv2-on');
      /* The covered page must not take focus or be read out behind the new screens. */
      ['.v2-topbar', '.v2-page', '.deck-bar'].forEach(function (sel) {
        var el = document.querySelector(sel);
        if (el && !el.hasAttribute('inert')) { el.setAttribute('inert', ''); madeInert.push(el); }
      });
      width = 0;
      realign();
      if (!MOCK) {
        if (!home.data) { var saved = homeCacheGet(); if (saved) paintHome(saved, true); }
        readHome();
        if (screensOn) refresh();
      }
    } else {
      document.documentElement.classList.remove('pv2-on');
      madeInert.forEach(function (el) { el.removeAttribute('inert'); });
      madeInert = [];
    }
  }

  if (NARROW.addEventListener) NARROW.addEventListener('change', sync);
  else NARROW.addListener(sync);
  sync();
})();

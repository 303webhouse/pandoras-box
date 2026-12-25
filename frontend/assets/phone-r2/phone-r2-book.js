/* BOOK in the new look (R-IV.1662; drawing: rulings\phone-r2\book). Loaded by phone-r2.js after Home's
 * first picture, so it costs the opening of the page nothing.
 *
 * ONE READ, /api/phone/book, signed in only. Everything is worked out by the hub; this file draws and
 * adds nothing up. Refused with 401, the page's own sign-in box opens (v2.js), as for the older panel.
 *
 * It opens on #book and one position on #book/1. The number says "one position", never which: what he
 * holds is not written into the address or the browser's history. Back closes one level at a time.
 * Recording a close, adding, closed trades and cash stay in the older panel (#positions), one tap away.
 *
 * Words only in the ? sheet. A missing figure is a dash; amber is late or missing, nothing else.
 */
(function () {
  'use strict';
  var K = window.r2kit;
  if (!K || window.r2Book) return;
  var esc = K.esc, num = K.num, has = K.has, clamp = K.clamp, hd = K.hd, C = K.colours;
  var DASH = '\u2014', MINUS = '\u2212', X = '\u00d7', DOTSEP = ' \u00b7 ';
  var root = K.root(), box = null, tabs = null, body = null, data = null, sel = null, acct = 'ALL', timer = 0, asked = 0, failed = false;
  var MON = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

  /* ── Words and numbers ── */
  function day(iso) { var m = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(iso || '')); return m ? MON[+m[2] - 1] + ' ' + (+m[3]) : ''; }
  /* Whole dollars; under one dollar the cents, or a small option's day would read as nothing. */
  function usd(v, sign) {
    if (v == null) return DASH;
    var a = Math.abs(v), t = a >= 1e6 ? (a / 1e6).toFixed(2) + 'M' : a >= 0.005 && a < 0.995 ? a.toFixed(2) : Math.round(a).toLocaleString('en-US');
    return (t === '0' ? '' : v < 0 ? MINUS : sign ? '+' : '') + '$' + t;
  }
  /* The ladder's cells are 46 px: from a thousand up they are written in thousands. */
  function short(v, sign) {
    var a = Math.abs(v);
    if (a < 999.5) return usd(v, sign);
    return (v < 0 ? MINUS : sign ? '+' : '') + '$' + (a / 1000).toFixed(a < 9950 ? 1 : 0) + 'K';
  }
  function pct(v, dp) { return v == null ? '' : K.signed(v, dp == null ? 1 : dp) + '%'; }
  function size(v) { return v == null ? '?' : (Math.round(v * 1000) / 1000).toLocaleString('en-US'); }
  function px(v) { return v == null ? DASH : v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function side(v) { return v == null || Math.abs(v) < 0.005 ? C.WHITE : v > 0 ? C.LIME : C.RED; }
  function amber(t) { return '<span style="color:' + C.AMBER + '">' + t + '</span>'; }
  function lateAt(iso) { return K.lateTime(iso).replace(' MT', '') || 'late'; }

  /* ── Drawing pieces ── */
  function abs(s) { return '<span style="position:absolute;' + s + '"></span>'; }
  function tile(label, big, colour, small, bar, tag, name) {
    return '<span class="r2-tile"' + (name ? ' data-b="' + name + '"' : '') + '><span class="r2-tl">' + label + (tag ? '<span>' + tag + '</span>' : '') + '</span>'
      + '<span class="r2-tn" style="color:' + (colour || C.WHITE) + '">' + big + '</span><span class="r2-ts">' + (small || '') + '</span>'
      + (bar || '<span style="height:8px;display:block"></span>') + '</span>';
  }
  function small(label, big, colour, wide) {
    return '<span class="r2b-small"><span class="r2-lb" style="letter-spacing:.3px">' + label + '</span><span class="m r2b-sv" style="color:' + (colour || C.WHITE)
      + (wide ? ';font-size:11px;letter-spacing:-.3px' : '') + '">' + big + '</span></span>';
  }
  function used(p, colour) {
    return '<span class="r2-ubar" role="img" aria-label="' + Math.round(p) + '%">' + abs('left:0;right:0;top:2px;height:4px;border-radius:2px;background:' + C.TRACK2)
      + abs('left:0;width:' + clamp(p, 0, 100).toFixed(1) + '%;top:2px;height:4px;border-radius:2px;background:' + (colour || C.GREY)) + '</span>';
  }
  /* REACH: the break-even in usual moves left. Green ground is past it; the tick is one usual move. */
  function reach(x) {
    if (x == null) return '';
    var at = x < 0 ? 30 * (1 + clamp(x, -1, 0)) : 30 + clamp(x, 0, 2) * 35;
    return '<span class="r2b-reach" role="img" aria-label="' + (x < 0 ? 'past it' : x.toFixed(1)) + '">'
      + abs('left:0;right:0;top:4px;height:4px;border-radius:2px;background:' + C.TRACK2)
      + abs('left:0;width:30%;top:4px;height:4px;border-radius:2px 0 0 2px;background:' + C.LIME + '59')
      + abs('left:65%;top:1px;width:1px;height:10px;background:' + C.DIM)
      + abs('left:calc(' + at.toFixed(1) + '% - 5px);top:1px;width:10px;height:10px;box-sizing:border-box;border-radius:50%;border:2px solid ' + C.CARD
        + ';background:' + (x < 0 ? C.LIME : C.WHITE)) + '</span>';
  }

  /* ── The top ── */
  function scopeTiles(s, key) {
    var t = s.today || {}, o = s.open || {}, r = s.room, c = s.cash, out = '';
    var name = t.finished && t.label ? esc(String(t.label).slice(0, 3).toUpperCase()) : 'TODAY';
    if (t.state === 'ok') {
      var some = t.of && t.counted < t.of ? amber(t.counted + '/' + t.of) : t.finished ? '<span style="color:' + C.DIM + '">CLOSE</span>' : '';
      out += tile(name, usd(t.usd, true), side(t.usd), pct(t.pct), K.usualBar(num(t.ud), side(t.usd) === C.WHITE ? C.GREY : side(t.usd)), some, 'today');
    } else out += tile(name, DASH, C.WHITE, amber('no reading'), '', '', 'today');
    var count = o.lines ? (o.priced < o.lines ? amber(o.priced + '/' + o.lines) : o.priced + '/' + o.lines) : '';
    if (o.state === 'ok') out += tile('OPEN', usd(o.usd, true), side(o.usd), pct(o.pct), '', count, 'open');
    else out += tile('OPEN', o.state === 'none' ? '$0' : DASH, C.WHITE, o.state === 'none' ? '' : amber('no price'), '', count, 'open');
    if (r) {
      if (r.state === 'ok') {
        var over = r.used_pct > 100;
        out += tile('ROOM', usd(r.usd), over ? C.RED : C.WHITE, r.used_pct + '% used', used(r.used_pct, over ? C.RED : C.GREY), '', 'room');
      } else out += tile('ROOM', DASH, C.WHITE, amber('no reading'), '', '', 'room');
    } else if (c) out += tile('CASH', usd(c.usd), C.WHITE, c.pct == null ? '' : c.pct + '%', c.pct == null ? '' : used(c.pct), '', 'cash');
    else out += tile('CASH', DASH, C.WHITE, amber('no reading'), '', '', 'cash');
    return '<div class="r2-tiles">' + out + '</div>';
  }
  function ladder(m) {
    if (!m || m.state !== 'ok') return '';
    var top = Math.max.apply(null, m.cells.map(function (c) { return Math.abs(c.usd); }).concat([1])), H = 27;
    var count = m.left_out && m.left_out.length ? amber(m.lines + '/' + (m.lines + m.left_out.length)) + ' ' : '';
    return '<section class="r2-card r2b-lad" data-b="moves">' + hd('IF SPY MOVES', count + '\u2248')
      + '<span class="r2b-cells" role="img" aria-label="IF SPY MOVES">' + m.cells.map(function (c) {
        var h = Math.max(2, Math.abs(c.usd) / top * H), up = c.usd >= 0, col = Math.round(c.usd) === 0 ? C.GREY : up ? C.LIME : C.RED;
        return '<span><span class="m" style="font-size:12px;margin-bottom:4px;color:' + C.GREY + '">' + K.signed(c.spy, 0) + '%</span>'
          + '<i style="height:' + H + 'px;align-items:flex-end"><b style="height:' + (up ? h : 0).toFixed(0) + 'px;background:' + col + ';border-radius:3px 3px 0 0"></b></i>'
          + '<u></u><i style="height:' + H + 'px"><b style="height:' + (up ? 0 : h).toFixed(0) + 'px;background:' + col + ';border-radius:0 0 3px 3px"></b></i>'
          + '<span class="m r2b-lv" style="color:' + col + '">' + short(c.usd, true) + '</span></span>';
      }).join('') + '</span></section>';
  }
  function sumOf(o) { return !o || o.state === 'no_reading' ? null : o.usd; }
  function smalls(s) {
    var opt = s.day1 && s.day1.of > 0, t = s.top || {}, out = [];
    var spy = s.spy1 && s.spy1.state === 'ok' ? s.spy1.usd : null, d = sumOf(s.day1), v = sumOf(s.vol1);
    out.push(small('SPY +1%', spy == null ? DASH : short(spy, true), side(spy)));
    if (opt) {
      out.push(small('ONE DAY', d == null ? DASH : short(d, true), side(d)));
      out.push(small('VOL +1', v == null ? DASH : short(v, true), side(v)));
    }
    var name = themeWord(t.theme), text = t.state === 'ok' ? esc(name) + ' ' + t.pct + '%' : DASH;
    out.push(small('TOP BET', text, t.state === 'ok' && t.pct > 50 ? C.TEAL : C.WHITE, text.length > 7));
    return '<div class="r2b-smalls" style="grid-template-columns:repeat(' + out.length + ',minmax(0,1fr))">' + out.join('') + '</div>';
  }
  var THEME_WORDS = { Semiconductors: 'SEMIS', Financials: 'BANKS', Technology: 'TECH', Utilities: 'UTILS', 'Consumer Discretionary': 'SPEND',
    'Consumer Staples': 'STAPLES', 'Communication Services': 'MEDIA', Healthcare: 'HEALTH', 'Health Care': 'HEALTH', Industrials: 'INDUST', 'Real Estate': 'REITS',
    'Precious Metals': 'METALS', 'Gold Miners': 'MINERS', 'Artificial Intelligence': 'AI' };
  function themeWord(t) { t = String(t || ''); return THEME_WORDS[t] || t.split(/[\s/&,-]+/)[0].slice(0, 7).toUpperCase(); }
  function expiries(e) {
    if (!e || e.state !== 'ok' || !e.days.length) return '';
    var top = Math.max.apply(null, e.days.map(function (d) { return d.usd || 0; }).concat([1]));
    return '<section class="r2-card r2b-exp" data-b="expiry">' + hd('AT RISK BY EXPIRY', e.missing ? amber('\u2265' + usd(e.total)) : usd(e.total))
      + '<span class="r2b-days" style="grid-template-columns:repeat(' + e.days.length + ',minmax(0,1fr))" role="img" aria-label="AT RISK BY EXPIRY">' + e.days.map(function (d) {
        return '<span><span class="m" style="font-size:11px;color:' + C.WHITE + '">' + (d.usd == null ? DASH : short(d.usd)) + '</span>'
          + '<b style="height:' + Math.max(2, (d.usd || 0) / top * 24).toFixed(0) + 'px;background:' + (d.soon ? C.TEAL : '#3a4d78') + '"></b>'
          + '<span class="m" style="font-size:11px;color:' + C.GREY + '">' + (d.more ? day(d.date).slice(0, 3) + '+' : day(d.date)) + '</span>'
          + '<span class="m" style="font-size:11px;color:' + C.TEAL + ';min-height:13px">' + (d.event ? esc(d.event.label) : '') + '</span></span>';
      }).join('') + '</span></section>';
  }

  /* R-IV.1674: his plan. The levels of SPY he buys at, how far each is from here, and the dated buys. The next one
     is teal, one that is done lime. A figure that would touch another is left out; its dot stays. */
  function planCard(p) {
    if (!p || !((p.levels || []).length || (p.buys || []).length)) return '';
    var now = num(p.now), lv = p.levels || [], buys = p.buys || [], all = lv.map(function (v) { return v.price; }).concat(now == null ? [] : [now]);
    var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), x = function (v) { return 9 + (v - lo) / (hi - lo || 1) * 86; };
    var next = lv.filter(function (v) { return !v.done; })[0], taken = [], out = '';
    var dot = function (at, size, border, fill) {
      return abs('left:calc(' + at.toFixed(1) + '% - ' + size / 2 + 'px);top:' + (10.5 - size / 2) + 'px;width:' + size + 'px;height:' + size + 'px;box-sizing:border-box;border-radius:50%;border:2px solid ' + border + ';background:' + fill);
    };
    var say = function (at, words) {
      if (taken.some(function (t) { return Math.abs(t - at) < 13; })) return;
      taken.push(at); out += '<span class="m" style="left:' + at.toFixed(1) + '%">' + words + '</span>';
    };
    lv.slice().sort(function (a, b) { return (b === next) - (a === next); }).forEach(function (v) {
      var c = v.done ? C.LIME : v === next ? C.TEAL : C.DIM, far = now == null ? null : (v.price / now - 1) * 100;
      out += dot(x(v.price), 11, c, v.done ? C.LIME : C.CARD);
      say(x(v.price), (far == null ? '' : '<b style="color:' + (v.done ? C.LIME : v === next ? C.TEAL : C.WHITE) + '">' + K.signed(far, Math.abs(far) < 3 ? 1 : 0) + '%</b>') + Math.round(v.price));
    });
    if (now != null) { out += dot(x(now), 13, C.CARD, C.WHITE); say(x(now), '<b>NOW</b>'); }
    return '<section class="r2-card r2b-plan" data-b="plan">' + hd('PLAN', now == null ? amber('no reading') : 'SPY ' + px(now))
      + (lv.length ? '<span class="r2b-ruler" role="img" aria-label="PLAN">' + abs('left:9%;width:86%;top:9px;height:3px;border-radius:2px;background:' + C.TRACK2) + out + '</span>' : '')
      + (buys.length ? '<div class="r2b-smalls" style="grid-template-columns:repeat(' + buys.length + ',minmax(0,1fr))">'
        + buys.map(function (b) { return small(day(b.date), esc(b.share), b.done ? C.LIME : b.soon ? C.TEAL : C.WHITE, b.share.length > 7); }).join('') + '</div>' : '') + '</section>';
  }

  /* ── The list ── */
  function pnlCell(l) {
    var under = l.pnl == null ? amber('no price') : l.late ? amber(esc(lateAt(l.mark_at))) : l.pnl_pct == null ? '' : pct(l.pnl_pct, Math.abs(l.pnl_pct) < 10 ? 1 : 0);
    return '<span class="r2b-pl"><b class="m" style="color:' + (l.late ? C.GREY : side(l.pnl)) + '">' + usd(l.pnl, true) + '</b><span class="m">' + under + '</span></span>';
  }
  function mark(l) {
    var e = (l.events || []).filter(function (x) { return x.label === 'EARN'; })[0] || (l.events || [])[0];
    return e ? ' <span style="color:' + C.TEAL + '">' + esc(e.label) + '</span>' : '';
  }
  function rowHtml(l) {
    var opt = l.kind === 'option', many = X + size(l.held), when = '<span style="color:' + (l.soon ? C.TEAL : C.GREY) + '">' + day(l.expiry) + DOTSEP + l.days + 'd</span>';
    /* The first column holds 142 px. A long name with long strikes gives its size to the line below, which gives up its report. */
    var tight = opt && l.ticker.length * 8.5 + 7 + (l.what.length + 1 + many.length) * 7.3 > 142;
    var what = opt ? esc(l.what) + (tight ? '' : ' ' + many) : size(l.held);
    var under = opt ? (tight ? '<span>' + many + '</span>' + when : when + mark(l)) : esc(label(l.account));
    var mid = opt ? reach(num(l.reach)) : l.share_pct == null ? '' : '<span class="r2b-reach">' + used(l.share_pct, '#5b6b88') + '</span>';
    return '<button type="button" class="r2b-row" data-b-line="' + esc(l.id) + '"><span class="r2b-id"><span><b class="m">' + esc(l.ticker) + '</b><span class="m r2b-w"'
      + (l.ticker.length * 8.5 + 7 + what.length * 7.3 > 142 ? ' style="font-size:11px;letter-spacing:-.5px"' : '') + '>' + what + '</span></span><span class="m r2b-u">' + under + '</span></span><span>' + mid + '</span>' + pnlCell(l) + '</button>';
  }
  function listHtml(lines) {
    var opt = lines.filter(function (l) { return l.kind === 'option'; }), sh = lines.filter(function (l) { return l.kind !== 'option'; });
    if (!lines.length) return '<section class="r2-card"><span class="r2-hd"><span class="r2-lb">NOTHING OPEN</span></span></section>';
    return '<section class="r2-card r2b-list">'
      + (opt.length ? '<span class="r2b-head"><span class="r2-lb">SOONEST FIRST</span><span class="r2-lb">REACH</span><span class="r2-lb" style="text-align:right">P&amp;L</span></span>' + opt.map(rowHtml).join('') : '')
      + (sh.length ? '<span class="r2-hd r2b-heads"><span class="r2-lb">SHARES</span><span class="r2-lb">SHARE OF ACCOUNT</span></span>' + sh.map(rowHtml).join('') : '')
      + '</section>';
  }
  function label(key) { var a = (data.accounts || []).filter(function (x) { return x.key === key; })[0]; return a ? a.label : key; }
  function bookHtml() {
    var s = (data.scopes || {})[acct] || (data.scopes || {}).ALL || {};
    var lines = (data.lines || []).filter(function (l) { return acct === 'ALL' || l.account === acct; });
    return scopeTiles(s, acct) + ladder(s.moves) + smalls(s) + expiries(s.expiry) + planCard(s.plan) + listHtml(lines)
      + '<button type="button" class="r2b-more m" data-b-old>ADD' + DOTSEP + 'CLOSED' + DOTSEP + 'CASH</button>';
  }

  /* ── One position ── */
  function payoffSvg(l) {
    var o = l.one, pts = o.line, W = 312, H = 116, lo = pts[0][0], hi = pts[pts.length - 1][0];
    var ys = pts.map(function (p) { return p[1]; }).concat([0, l.pnl || 0]), top = Math.max.apply(null, ys), low = Math.min.apply(null, ys), pad = (top - low) * 0.09 || 1;
    var x = function (p) { return (p - lo) / (hi - lo) * W; }, y = function (v) { return (top + pad - v) / (top - low + 2 * pad) * H; };
    var full = [];                                       // the line with its zero crossings put in, so each side fills to zero
    pts.forEach(function (p, i) {
      if (i && (pts[i - 1][1] < 0) !== (p[1] < 0) && p[1] !== pts[i - 1][1]) {
        var a = pts[i - 1]; full.push([a[0] + (0 - a[1]) * (p[0] - a[0]) / (p[1] - a[1]), 0]);
      }
      full.push(p);
    });
    var area = function (keep) {
      return 'M' + x(lo).toFixed(1) + ' ' + y(0).toFixed(1) + full.map(function (p) { return 'L' + x(p[0]).toFixed(1) + ' ' + y(keep(p[1])).toFixed(1); }).join('') + 'L' + x(hi).toFixed(1) + ' ' + y(0).toFixed(1) + 'Z';
    };
    var r = o.range, out = '<svg role="img" aria-label="P&amp;L at expiry" width="100%" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">';
    if (r) out += '<rect x="' + x(r[0]).toFixed(1) + '" y="0" width="' + (x(r[1]) - x(r[0])).toFixed(1) + '" height="' + H + '" fill="' + C.TEAL + '" opacity="0.13"/>';
    out += '<path d="' + area(function (v) { return Math.max(v, 0); }) + '" fill="' + C.LIME + '" opacity="0.2"/><path d="' + area(function (v) { return Math.min(v, 0); }) + '" fill="' + C.RED + '" opacity="0.25"/>'
      + '<line x1="0" x2="' + W + '" y1="' + y(0).toFixed(1) + '" y2="' + y(0).toFixed(1) + '" stroke="' + C.DIM + '" stroke-width="1"/>'
      + '<polyline points="' + pts.map(function (p) { return x(p[0]).toFixed(1) + ',' + y(p[1]).toFixed(1); }).join(' ') + '" fill="none" stroke="' + C.GREY + '" stroke-width="2" stroke-linejoin="round"/>';
    out += '<line x1="' + x(o.now).toFixed(1) + '" x2="' + x(o.now).toFixed(1) + '" y1="0" y2="' + H + '" stroke="' + C.WHITE + '" stroke-width="1" stroke-dasharray="3 3"/></svg>';
    var dot = l.pnl == null ? '' : '<i style="left:' + (x(o.now) / W * 100).toFixed(2) + '%;top:' + (y(l.pnl) - 7).toFixed(1) + 'px;background:' + (l.late ? C.GREY : side(l.pnl)) + '"></i>';
    /* The prices under it: now always, then the usual range, then the strikes; one that would touch another is left out. */
    var labels = [], put = function (p, text, colour) {
      var c = x(p), w = text.length * 6.7;
      c = clamp(c, w / 2, W - w / 2);
      if (labels.some(function (q) { return Math.abs(q.c - c) < (q.w + w) / 2 + 6; })) return;
      labels.push({ c: c, w: w, html: '<span class="m" style="left:' + (c / W * 100).toFixed(2) + '%;color:' + colour + '">' + text + '</span>' });
    };
    var dp = function (p) { return p >= 1000 ? p.toFixed(0) : p.toFixed(1); };
    put(o.now, dp(o.now), C.WHITE);
    if (r) { put(r[0], dp(r[0]), C.TEAL); put(r[1], dp(r[1]), C.TEAL); }
    pts.slice(1, -1).forEach(function (p) { put(p[0], String(p[0]), C.GREY); });
    return '<span class="r2b-pay">' + out + dot + '</span><span class="r2b-ax">' + labels.map(function (q) { return q.html; }).join('') + '</span>';
  }
  function timeline(l) {
    if (!l.expiry || !(l.events || []).length || !l.days) return '';
    var t0 = Date.parse(data.built_at), end = Date.parse(l.expiry + 'T21:00:00Z'), used2 = [];
    var at = function (d) { return clamp((Date.parse(d + 'T18:00:00Z') - t0) / (end - t0), 0, 1) * 92 + 4; };
    var dot = function (p, c) { return '<i style="left:calc(' + p.toFixed(1) + '% - 5px);background:' + c + '"></i>'; }, text = '';
    var say = function (p, words, colour) {               // above the line when below is taken, and not at all when both are
      var w = words.length * 6.7 / 312 * 100, c = clamp(p, w / 2 + 1, 99 - w / 2);
      for (var row = 0; row < 2; row++) {
        var free = used2.every(function (q) { return q.row !== row || Math.abs(q.c - c) > (q.w + w) / 2 + 1.5; });
        if (free) {
          used2.push({ row: row, c: c, w: w });
          text += '<span class="m" style="left:' + c.toFixed(1) + '%;top:' + (row ? 0 : 33) + 'px;color:' + colour + '">' + words + '</span>';
          return;
        }
      }
    };
    say(4, 'TODAY', C.WHITE); say(96, day(l.expiry), C.WHITE);
    l.events.slice(0, 6).forEach(function (e) { say(at(e.date), esc(e.label) + ' ' + day(e.date), C.TEAL); });
    var rep = l.report && num(l.report.priced_pct), usual = l.report && num(l.report.usual_pct);
    return '<section class="r2-card r2b-tl">' + hd('BEFORE IT EXPIRES', !rep ? '' : '<span style="color:' + C.TEAL + '">report \u00b1' + rep.toFixed(1) + '%</span>' + (usual ? ' usual ' + usual.toFixed(1) + '%' : '')) + '<span class="r2b-line" role="img" aria-label="BEFORE IT EXPIRES"><u></u>'
      + l.events.slice(0, 6).map(function (e) { return dot(at(e.date), C.TEAL); }).join('') + dot(4, C.WHITE) + dot(96, C.WHITE) + text + '</span></section>';
  }
  function piecesHtml(l) {
    if (l.pieces.length < 2) return '';
    return '<section class="r2-card r2b-list">' + hd(l.pieces.length + ' BUYS', 'RECORD A CLOSE \u203a') + l.pieces.map(function (p) {
      return '<button type="button" class="r2b-row" data-b-close="' + p.id + '"><span class="r2b-id"><span><b class="m" style="font-weight:400">' + size(p.held) + '</b></span><span class="m r2b-u">' + day(p.since) + '</span></span>'
        + '<span class="m" style="font-size:12px;color:' + C.GREY + '">' + px(p.average) + '</span>' + pnlCell({ pnl: p.pnl, pnl_pct: p.pnl_pct }) + '</button>';
    }).join('') + '</section>';
  }
  function oneHtml(l) {
    var o = l.one || {}, opt = l.kind === 'option', live = o.now != null, buys = l.pieces.length;
    var out = '<div class="r2b-top"><span><span class="r2b-name"><b>' + esc(l.ticker) + '</b><span class="m">' + (opt ? esc(l.what) + ' ' + X : '') + size(l.held) + '</span></span>'
      + '<span class="m r2b-u">' + esc(label(l.account)) + DOTSEP + (buys > 1 ? buys + ' buys since ' : 'since ') + day(l.since) + '</span></span>'
      + '<button type="button" class="r2b-x m" data-b-back aria-label="CLOSE">\u00d7</button></div>';
    var legend = o.line ? '<span class="r2-leg" style="gap:10px"><span class="r2-leg"><i style="width:12px;height:2px;background:' + C.GREY + '"></i>at expiry</span>'
      + (o.range ? '<span class="r2-leg"><i style="width:12px;height:9px;background:' + C.TEAL + '59"></i>usual range</span>' : '') + '</span>' : '';
    out += '<section class="r2-card r2b-one">' + hd('P&amp;L', l.late ? amber(esc(lateAt(l.mark_at))) : legend)
      + '<span class="r2-hd"><span class="r2-huge" style="color:' + (l.late ? C.GREY : side(l.pnl)) + '">' + usd(l.pnl, true) + '</span><span class="r2-bn" style="font-size:15px;color:'
      + (l.late ? C.GREY : side(l.pnl)) + '">' + (l.pnl == null ? amber('no price') : pct(l.pnl_pct)) + '</span></span>' + (o.line && live ? payoffSvg(l) : '') + '</section>';
    var ud = o.day_pct != null && o.usual_day_pct ? o.day_pct / o.usual_day_pct : null;
    var now = tile(o.now_kind === 'close' ? 'CLOSE' : 'NOW', px(o.now), live && o.day_pct != null ? side(Math.abs(o.day_pct) < 0.05 ? 0 : o.day_pct * 100) : C.WHITE,
      !live ? amber('no reading') : o.now_kind === 'late' ? amber(esc(lateAt(o.now_at))) : pct(o.day_pct),
      ud == null ? '' : K.usualBar(ud, o.day_pct >= 0 ? C.LIME : C.RED));
    if (!opt) {
      return out + '<div class="r2-tiles">' + now + tile('AVERAGE', px(l.average), C.WHITE, 'what it cost', '') + tile('WORTH', usd(l.value), C.WHITE, 'if sold now', '') + '</div>'
        + '<div class="r2b-smalls" style="grid-template-columns:repeat(3,minmax(0,1fr))">' + small('SPY +1%', o.spy1 == null ? DASH : short(o.spy1, true), side(o.spy1))
        + small('SHARE', l.share_pct == null ? DASH : l.share_pct + '%') + small('PAID', usd(l.cost)) + '</div>' + piecesHtml(l) + closeButton(l);
    }
    var be = o.break_even == null ? tile('BREAK-EVEN', DASH, C.WHITE, '', '')
      : tile('BREAK-EVEN', px(o.break_even), C.WHITE, l.reach != null && l.reach < 0 ? '<span style="color:' + C.LIME + '">past it</span>' : 'needs ' + pct(o.needs_pct), reach(num(l.reach)));
    var whole = l.since && l.expiry ? Math.max(1, (Date.parse(l.expiry) - Date.parse(l.since)) / 864e5) : 0;
    out += '<div class="r2-tiles">' + now + be + tile('DAYS LEFT', String(l.days), l.soon ? C.TEAL : C.WHITE, day(l.expiry), whole ? used(100 * (1 - l.days / whole), l.soon ? C.TEAL : C.GREY) : '')
      + tile('MAX GAIN', o.gain_open ? 'NO LIMIT' : usd(o.max_gain), C.WHITE, o.made_pct > 0 ? o.made_pct + '% made' : '', o.made_pct > 0 ? used(o.made_pct, C.LIME) : '')
      + tile('MAX LOSS', o.loss_open ? 'NO LIMIT' : usd(o.max_loss), o.loss_open ? C.RED : C.WHITE, o.loss_open || o.max_loss == null ? '' : l.cost > 0 ? 'what it cost' : 'at worst', '')
      + tile('WORTH', l.value == null ? DASH : usd(Math.abs(l.value)), C.WHITE, l.value == null ? amber('no price') : l.value < 0 ? 'to buy back' : 'if sold now', '') + '</div>';
    out += '<div class="r2b-smalls" style="grid-template-columns:repeat(3,minmax(0,1fr))">' + [['STOCK +$1', o.stock1], ['ONE DAY', o.day1], ['VOL +1', o.vol1]].map(function (t) {
      return small(t[0], t[1] == null ? DASH : usd(t[1], true), side(t[1]));
    }).join('') + '</div>';
    return out + timeline(l) + piecesHtml(l) + closeButton(l);
  }
  function closeButton(l) { return l.pieces.length === 1 ? '<button type="button" class="r2b-act m" data-b-close="' + l.pieces[0].id + '">RECORD A CLOSE</button>' : ''; }

  /* ── The ? sheet ── */
  function keyHtml() {
    var b = function (t, c) { return '<span class="m" style="font-size:15px;font-weight:600;color:' + (c || C.WHITE) + '">' + t + '</span>'; };
    var rows = [[b('ROOM'), 'What the options account may still put at risk.'], [b('40/41', C.GREY), 'Lines with a price, out of all of them.'],
      [b('\u2248', C.GREY), 'IF SPY MOVES: each line moves by its own beta. An estimate, all at once, volatility unchanged.'],
      [b('ONE DAY'), 'What time takes from the options by tomorrow.'], [b('VOL +1'), 'What they make if options get one point dearer.'],
      [b('TOP BET'), 'The largest single bet, as a share of all the lines could lose.'],
      [reach(-0.6), 'REACH. Green dot: past break-even already.'], [reach(0.5), 'Before the tick: a usual move gets it there.'],
      [reach(1.6), 'Past the tick: it needs more than a usual move.'], [b('7d', C.TEAL), 'Teal: seven days or less, or a report before expiry.'],
      [b('\u00b16.1%', C.TEAL), 'Report: the move its options charge for, then the usual one.'], [b('\u22125%', C.TEAL), 'PLAN: how far SPY is from the next level. Green is done.']];
    return '<section class="r2-card r2-key-card">' + hd('HOW TO READ BOOK', '') + '<div>' + rows.map(function (r) {
      return '<div class="r2-krow"><span class="r2-kpic">' + r[0] + '</span><span class="r2-ktext">' + r[1] + '</span></div>';
    }).join('') + '</div></section><div class="r2-foot"><button type="button" class="r2-close m" data-r2-close>CLOSE</button></div>';
  }

  /* ── State ── */
  /* R-IV.1664: on the wide page BOOK is a column of its own, always there, and no address changes. */
  var WIDE = !!K.column;
  function isOpen() { return !!box && !box.hidden; }
  function level() { if (WIDE) return sel ? 2 : 1; var m = /^#book(\/1)?$/.exec(location.hash || ''); return !m ? 0 : m[1] && sel ? 2 : 1; }
  function lineBy(id) { return ((data && data.lines) || []).filter(function (l) { return l.id === id; })[0]; }
  /* R-IV.1673(a): the account buttons are drawn once and stay; only what is under them is drawn again. The light
     that runs from one to the next is a second copy of the row, dark letters on teal, cut to one button (the CSS). */
  function drawTabs() {
    var list = data ? [{ key: 'ALL', label: 'ALL' }].concat(data.accounts || []) : [], names = list.map(function (a) { return a.key + ' ' + a.label; }).join('|');
    if (tabs.getAttribute('data-names') !== names) {
      tabs.setAttribute('data-names', names);
      tabs.style.setProperty('--n', list.length || 4);
      tabs.innerHTML = !list.length ? new Array(5).join('<span></span>') : list.map(function (a) {
        return '<button type="button" role="tab" class="m" data-b-acct="' + esc(a.key) + '">' + esc(a.label) + '</button>';
      }).join('') + '<span class="r2b-lit m" aria-hidden="true">' + list.map(function (a) { return '<span>' + esc(a.label) + '</span>'; }).join('') + '</span>';
    }
    list.forEach(function (a, i) {
      tabs.children[i].setAttribute('aria-selected', String(a.key === acct));
      if (a.key === acct) tabs.style.setProperty('--k', i);
    });
  }
  function paint() {
    if (!isOpen()) return;
    var one = level() === 2 && lineBy(sel), keep = box.getAttribute('data-view') === (one ? sel : acct) ? box.scrollTop : 0;
    tabs.hidden = !!one || (!data && failed);
    drawTabs();
    if (data) body.innerHTML = one ? oneHtml(one) : bookHtml();
    else body.innerHTML = failed ? '<section class="r2-card">' + hd('BOOK', amber('no reading')) + '</section>' : EMPTY;
    box.setAttribute('data-view', one ? sel : acct);
    box.scrollTop = keep;
  }
  var EMPTY = '<div class="r2-tiles">' + new Array(4).join('<span class="r2-tile"></span>') + '</div><span class="r2-card" style="height:128px"></span>'
    + '<span class="r2-card" style="height:46px"></span><span class="r2-card" style="height:104px"></span><span class="r2-card" style="height:260px"></span>';
  function read(fresh) {
    if (!isOpen() || document.hidden) return;
    asked = Date.now();
    K.getJson('/api/phone/book' + (fresh ? '?fresh=1' : '')).then(function (d) {
      if (!has(d) || d.state !== 'ok') { failed = !data; paint(); return; }
      /* An answer served while a newer one is being built is asked for again soon. */
      data = d; failed = false; paint();
      if (num(d.age_s) > 20) setTimeout(function () { read(false); }, 2500);
    }, function (e) { if (e && e.status === 401) { data = null; sel = null; } failed = !data; paint(); });
  }
  function sync() {
    if (WIDE) { paint(); return; }
    var on = level() > 0 && document.documentElement.classList.contains('r2-on');
    if (on === isOpen()) { paint(); return; }
    box.hidden = !on;
    root.classList.toggle('r2-in-book', on);
    K.track().toggleAttribute('inert', on);
    root.querySelector('[data-r2-book]').setAttribute('aria-expanded', String(on));
    clearInterval(timer);
    if (on) { K.closeKey(); paint(); read(false); timer = setInterval(function () { if (Date.now() - asked > 14000) read(false); }, 15000); }
    else { sel = null; body.innerHTML = ''; }
  }
  function go(hash) {
    if (WIDE) { paint(); return; }
    history.pushState(null, '', location.pathname + location.search + hash);
    sync();
  }
  function open() { if (!isOpen()) go('#book'); }
  function close() { if (isOpen()) go(''); }
  /* A close is recorded in the older panel's own form: open that position there, then its form. */
  function recordClose(id) {
    location.hash = '#positions/' + id;
    var tries = 0, wait = setInterval(function () {
      var b = document.querySelector('.pp-panel.open [data-pq-act="close"]');
      if (b) { clearInterval(wait); b.click(); } else if (++tries > 50) clearInterval(wait);
    }, 120);
  }

  box = document.createElement('div');
  box.className = 'r2-bookbox'; box.hidden = !WIDE;
  box.innerHTML = '<div class="r2b-tabs" role="tablist"></div><div class="r2b-body"></div>';
  tabs = box.firstChild; body = box.lastChild;
  if (WIDE) K.column().appendChild(box);
  else root.querySelector('.r2-main').insertBefore(box, root.querySelector('.r2-keybox'));
  box.addEventListener('click', function (e) {
    var t = e.target.closest('[data-b-acct],[data-b-line],[data-b-back],[data-b-old],[data-b-close]');
    if (!t) return;
    if (t.hasAttribute('data-b-acct')) { acct = t.getAttribute('data-b-acct'); paint(); }
    else if (t.hasAttribute('data-b-line')) { sel = t.getAttribute('data-b-line'); go('#book/1'); box.scrollTop = 0; }
    else if (t.hasAttribute('data-b-back')) { if (WIDE) { sel = null; paint(); } else history.back(); }
    else if (t.hasAttribute('data-b-old')) location.hash = '#positions';
    else recordClose(Number(t.getAttribute('data-b-close')));
  });
  window.addEventListener('popstate', sync);
  window.addEventListener('hashchange', sync);
  window.addEventListener('v2:book', function () { read(true); });      // the book was re-read: a close or an add went in
  document.addEventListener('visibilitychange', function () { if (!document.hidden) read(false); });
  window.r2Book = { open: open, close: close, isOpen: isOpen, key: keyHtml, sync: sync };
  sync();
  if (WIDE) { read(false); setInterval(function () { if (Date.now() - asked > 14000) read(false); }, 15000); }
})();

/* Phone view (R-IV.1542 skeleton; default on phones since R-IV.1566).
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

  var CLASSIC_LINK = '<a class="pv2-classic" href="/app?phone=classic">Classic view</a>';

  function homeScreen() {
    if (!MOCK) {
      return '<div class="pv2-screen pv2-home" role="group" aria-label="Home">'
        + answer(1, 'THE MARKET', NOT_WIRED)
        + answer(3, 'WHAT OPTIONS CHARGE', NOT_WIRED)
        + answer(5, 'WHAT\'S NEXT', NOT_WIRED)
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
    return '<div class="pv2-screen" role="group" aria-label="' + SCREENS[n] + '">' + pills(n)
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
      + swipeScreen(1, MOCK ? mockMarketCard() : notWiredCard(1))
      + swipeScreen(2, notWiredCard(2))
      + swipeScreen(3, notWiredCard(3))
      + swipeScreen(4, notWiredCard(4))
      + swipeScreen(5, notWiredCard(5))
      + swipeScreen(6, notWiredCard(6))
      + swipeScreen(7, notWiredCard(7))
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

  /* ── Behaviour ───────────────────────────────────────────────────────── */
  var root = null;
  var track, dotsBox;
  var index = 0;
  var width = 0;
  var frame = 0;
  var madeInert = [];

  function mark(i) {
    index = Math.max(0, Math.min(SCREENS.length - 1, i));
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

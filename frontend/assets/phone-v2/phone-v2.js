/* Phone redesign, phase 1 skeleton (R-IV.1542). MOCK.
 *
 * Loaded only with ?phone=v2 (the loader in v2.html). Shows only at 768px or narrower.
 * It builds ONE new container on <body> and covers the page with it. It does not move,
 * re-parent or delete any tile, does not read or write the saved layout, and makes no
 * server call. Every figure and sentence below is invented sample content.
 * The page underneath keeps running as it does today.
 */
(function () {
  'use strict';

  var NARROW = window.matchMedia('(max-width: 768px)');
  var SCREENS = ['Home', 'Market', 'Flow', 'Fear and Crowd', 'Breadth and Leaders', 'Plan and Next', 'Levels', 'Backdrop'];
  var PILLS = ['MARKET', 'FLOW', 'FEAR', 'BREADTH', 'PLAN', 'LEVELS', 'BACKDROP']; // screens 1..7

  function chevron(stroke, size) {
    return '<svg aria-hidden="true" width="' + size + '" height="' + size + '" viewBox="0 0 14 14" fill="none" stroke="'
      + stroke + '" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3l4 4-4 4"/></svg>';
  }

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

  function homeScreen() {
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
        nextRow('Mon', 'Sample plan step, made up', '#14b8a6')
        + nextRow('Wed', 'Sample report, 9:00 am', '#e2e8f0')
        + nextRow('Line', 'Index is 10% above a sample line, 90.00', '#8b98ad'))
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

  function marketCard() {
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
      + '<div class="pv2-setups">Setups: frozen to 2027-03-31 · long side not graded</div>'
      + '<span class="pv2-grow"></span>'
      + '<span class="pv2-age pv2-mono">Prices 1 min old · breadth from Friday\'s close · 498 of 503 stocks counted</span>';
  }

  function level(dot, price, priceColor, note, noteColor) {
    return '<div class="pv2-level"><span class="pv2-mark" style="' + dot + '"></span>'
      + '<span class="pv2-px pv2-mono" style="color:' + priceColor + '">' + price + '</span>'
      + '<span class="pv2-level-note" style="color:' + noteColor + '">' + note + '</span></div>';
  }

  function weekRow(day, text, color) {
    return '<span class="pv2-next"><span class="pv2-when pv2-mono">' + day + '</span>'
      + '<span style="font-size:15px;color:' + color + '">' + text + '</span></span>';
  }

  function planCard() {
    return '<div class="pv2-stack"><span class="pv2-label pv2-mono">SAMPLE PLAN</span>'
      + '<span class="pv2-word pv2-orbit" style="color:#14b8a6">STEP 1 · MON</span>'
      + '<span class="pv2-lead">A made-up step in a made-up account. Nothing on this screen is a real plan.</span></div>'
      + '<div class="pv2-stack8"><span style="font-size:13px;color:#8b98ad">Sample price lines, on weekly closes</span><div class="pv2-rows">'
      + level('background:#e2e8f0', '100.00', '#e2e8f0', 'Index now', '#e2e8f0')
      + level('background:#70829d', '95.00', '#8b98ad', 'Crossed earlier · used', '#8b98ad')
      + level('border:1.5px solid #f5a524', '90.00', '#f5a524', 'Next · 10% below · sample step B', '#8b98ad')
      + level('border:1.5px solid #70829d', '80.00', '#8b98ad', '20% below · sample step C', '#8b98ad')
      + '</div></div>'
      + '<div class="pv2-split"><span class="pv2-q">Sample rule</span><span style="font-size:14px">Triggered earlier · example only</span></div>'
      + '<div class="pv2-week"><span class="pv2-label pv2-mono">THIS WEEK</span>'
      + weekRow('Tue', 'Sample report, 9:00 am', '#e2e8f0')
      + weekRow('Thu', 'Another sample report, 9:00 am', '#e2e8f0')
      + weekRow('Fri', '2 sample items end', '#8b98ad')
      + '</div>'
      + '<span class="pv2-grow"></span>'
      + '<span class="pv2-age pv2-mono">Sample rules · price 1 min old · made-up figures</span>';
  }

  /* Not drawn yet (R-IV.1542(i)): the frame, the title and empty rows. No figures. */
  function placeholderCard(n, extra) {
    var title = SCREENS[n].toUpperCase();
    return '<div class="pv2-stack"><span class="pv2-label pv2-mono">' + title + '</span>'
      + '<span class="pv2-lead">Not drawn yet.</span></div>'
      + '<div class="pv2-rows">'
      + '<div class="pv2-slot"><span>Placeholder row</span><span class="pv2-mono">—</span></div>'
      + '<div class="pv2-slot"><span>Placeholder row</span><span class="pv2-mono">—</span></div>'
      + (extra || '<div class="pv2-slot"><span>Placeholder row</span><span class="pv2-mono">—</span></div>')
      + '</div>'
      + '<span class="pv2-grow"></span>'
      + '<span class="pv2-age pv2-mono">Mock · nothing on this screen is read from anywhere</span>';
  }

  /* River keeps no screen of its own: the link goes to today's page, where River lives. */
  var RIVER_LINK = '<a class="pv2-slot" href="/app"><span>River (opens today\'s page)</span>' + chevron('#14b8a6', 14) + '</a>';

  /* ── Book ────────────────────────────────────────────────────────────── */
  function riskRow(when, width, color, amount) {
    return '<div class="pv2-risk-row"><span class="pv2-risk-when">' + when + '</span>'
      + '<span class="pv2-risk-bar"><i style="width:' + width + ';background:' + color + '"></i></span>'
      + '<span class="pv2-risk-amt pv2-mono">' + amount + '</span></div>';
  }

  function bookPanel() {
    return '<div class="pv2-book" role="group" aria-label="My book" hidden>'
      + '<section class="pv2-card">'
      + '<div class="pv2-row-between"><span class="pv2-label pv2-mono">MY BOOK</span>'
      + '<button type="button" class="pv2-close" data-pv2-close aria-label="Close book"><svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button></div>'
      + '<div class="pv2-baseline"><span class="pv2-today pv2-mono">+$84</span><span class="pv2-q">today</span></div>'
      + '<div class="pv2-three">'
      + '<span><span class="pv2-fig pv2-mono">5</span><span class="pv2-small">open</span></span>'
      + '<span><span class="pv2-fig pv2-mono">$296</span><span class="pv2-small">at risk</span></span>'
      + '<span><span class="pv2-fig pv2-mono">Fri</span><span class="pv2-small">next expiry</span></span></div>'
      + '<div class="pv2-risk"><span style="font-size:13px;color:#8b98ad">Money at risk, by expiry</span>'
      + riskRow('This week', '46%', '#f5a524', '$136')
      + riskRow('Next week', '20%', '#8b98ad', '$60')
      + riskRow('Later', '34%', '#8b98ad', '$100')
      + '</div><div class="pv2-warnline">1 position is fighting its trend</div></section>'
      + '<button type="button" class="pv2-primary" data-pv2-unwired><span style="display:flex;flex-direction:column;gap:2px">'
      + '<span style="font-size:16px;font-weight:600">Stamp a trade</span><span style="font-size:12px">Screenshot, why, how sure, where you\'re wrong</span></span>'
      + chevron('#050810', 16) + '</button>'
      + '<button type="button" class="pv2-secondary" data-pv2-unwired><span>All 5 positions</span>' + chevron('#70829d', 14) + '</button>'
      + '<span class="pv2-grow"></span>'
      + '<span class="pv2-age pv2-mono" style="padding:0 4px">Marks 4 min old · your broker app is the record</span>'
      + '</div>';
  }

  function shell() {
    var dots = '';
    SCREENS.forEach(function () { dots += '<i></i>'; });
    return '<div class="pv2-top"><span class="pv2-brand pv2-orbit">PANDORA</span><span class="pv2-grow"></span>'
      + '<span class="pv2-stamp pv2-mono">MOCK</span><span class="pv2-sample pv2-mono">SAMPLE DATA</span>'
      + '<span class="pv2-health" role="img" aria-label="Sample: all feeds healthy"></span></div>'
      + '<div class="pv2-main">'
      + '<div class="pv2-track">'
      + homeScreen()
      + swipeScreen(1, marketCard())
      + swipeScreen(2, placeholderCard(2))
      + swipeScreen(3, placeholderCard(3))
      + swipeScreen(4, placeholderCard(4))
      + swipeScreen(5, planCard())
      + swipeScreen(6, placeholderCard(6))
      + swipeScreen(7, placeholderCard(7, RIVER_LINK))
      + '</div>'
      + '<div class="pv2-dots" role="img"><span class="pv2-dotrow">' + dots + '</span><span class="pv2-more">swipe for more</span></div>'
      + bookPanel()
      + '<div class="pv2-toast" role="status" aria-live="polite"></div>'
      + '</div>'
      + '<nav class="pv2-nav" aria-label="Decks and book">'
      + '<a class="pv2-deck pv2-mono" href="/app?phone=v2" aria-current="page">AGORA</a>'
      + '<a class="pv2-deck pv2-mono" href="/app/stater">STATER</a>'
      + '<a class="pv2-deck pv2-mono" href="/app/analytics">ABACUS</a>'
      + '<button type="button" class="pv2-bookbtn pv2-mono" data-pv2-book><svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2 3h10M2 7h10M2 11h6"/></svg>BOOK</button>'
      + '</nav>';
  }

  /* ── Behaviour ───────────────────────────────────────────────────────── */
  var root = null;
  var track, dotsBox, book, toast, deckHome, bookBtn;
  var index = 0;
  var width = 0;
  var frame = 0;
  var toastTimer = 0;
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

  function showBook(open) {
    book.hidden = !open;
    track.hidden = open;
    dotsBox.hidden = open;
    toast.textContent = '';
    if (open) {
      bookBtn.setAttribute('aria-current', 'page');
      deckHome.removeAttribute('aria-current');
      book.scrollTop = 0;
      book.querySelector('[data-pv2-close]').focus({ preventScroll: true });
    } else {
      bookBtn.removeAttribute('aria-current');
      deckHome.setAttribute('aria-current', 'page');
      width = track.clientWidth;
      go(index, false);
      centrePills();
    }
  }

  function unwired() {
    toast.textContent = 'not wired';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.textContent = ''; }, 2500);
  }

  function build() {
    root = document.createElement('div');
    root.id = 'pv2';
    root.setAttribute('aria-label', 'Phone screens, mock');
    root.innerHTML = shell();
    document.body.appendChild(root);

    track = root.querySelector('.pv2-track');
    dotsBox = root.querySelector('.pv2-dots');
    book = root.querySelector('.pv2-book');
    toast = root.querySelector('.pv2-toast');
    deckHome = root.querySelector('.pv2-deck[aria-current="page"]');
    bookBtn = root.querySelector('[data-pv2-book]');

    track.addEventListener('scroll', function () {
      if (frame) return;
      frame = requestAnimationFrame(function () {
        frame = 0;
        if (track.clientWidth) mark(Math.round(track.scrollLeft / track.clientWidth));
      });
    }, { passive: true });

    root.addEventListener('click', function (e) {
      var el = e.target.closest('[data-pv2-go], [data-pv2-book], [data-pv2-close], [data-pv2-unwired]');
      if (!el) return;
      if (el.hasAttribute('data-pv2-go')) go(Number(el.getAttribute('data-pv2-go')), true);
      else if (el.hasAttribute('data-pv2-book')) showBook(book.hidden);
      else if (el.hasAttribute('data-pv2-close')) showBook(false);
      else unwired();
    });

    window.addEventListener('resize', function () {
      if (!document.documentElement.classList.contains('pv2-on') || !book.hidden) return;
      if (track.clientWidth && track.clientWidth !== width) {
        width = track.clientWidth;
        go(index, false);
        centrePills();
      }
    });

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
      if (book.hidden) {
        width = track.clientWidth;
        go(index, false);
        centrePills();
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

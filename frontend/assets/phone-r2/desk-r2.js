/* The wide page (R-IV.1664; drawing: rulings\phone-r2\desk). Everything the phone shows, on one screen.
 *
 * IT DRAWS NOTHING OF ITS OWN. Every card comes from phone-r2.js (window.r2draw) and phone-r2-book.js, out of
 * the same answers (/api/phone/home, /api/phone/screen/<name>, /api/phone/book), so the phone and the desktop
 * cannot say two different things. This file only puts the cards in columns and asks for the answers.
 *
 * /app on a window wider than 768px; /app?wide=old is the older desktop. That one, underneath, is held back
 * (v2.html's pv2PhoneHeld), as it is under the phone, and starts when BOOK's older panel is opened.
 */
(function () {
  'use strict';
  var D = window.r2draw;
  if (!D || window.r2Desk) return;
  var NARROW = window.matchMedia('(max-width: 768px)');
  var html = document.documentElement, root, strip, cols, key, at = {}, shape = 0;

  var TITLES = { levels: 'LEVELS', next: 'NEXT', breadth: 'BREADTH', futures: 'FUTURES', rates: 'RATES', flow: 'FLOW', sectors: 'SECTORS', vol: 'VOL',
    calendar: 'CALENDAR', world: 'WORLD', book: 'BOOK' };
  /* One answer can fill two places: its first card, and the others. */
  var PLACES = { levels: ['levels'], next: ['next', 'calendar'], sectors: ['sectors', 'breadth'], futures: ['futures'], rates: ['rates'], flow: ['flow'], vol: ['vol'] };
  var NAMES = Object.keys(PLACES);
  var SHAPES = {
    5: [['levels', 'next'], ['futures', 'rates'], ['flow', 'sectors', 'breadth', 'world'], ['vol', 'calendar'], ['book']],
    4: [['levels', 'vol'], ['futures', 'rates', 'world'], ['flow', 'sectors', 'breadth', 'next'], ['book', 'calendar']],
    3: [['levels', 'vol', 'sectors'], ['futures', 'flow', 'rates', 'breadth', 'world'], ['book', 'next', 'calendar']],
    2: [['levels', 'vol', 'flow', 'sectors', 'breadth', 'world'], ['book', 'futures', 'rates', 'next', 'calendar']]
  };
  function count() { var w = window.innerWidth; return w >= 1640 ? 5 : w >= 1300 ? 4 : w >= 980 ? 3 : 2; }

  function shell() {
    return '<header class="r2-top"><button type="button" class="r2-brand" data-w-top aria-label="PANDORA">PANDORA</button>'
      + '<nav class="r2w-decks" aria-label="AGORA STATER ABACUS CLASSIC"><a class="r2-deck m" href="/app" aria-current="page">AGORA</a><a class="r2-deck m" href="/app/stater">STATER</a>'
      + '<a class="r2-deck m" href="/app/analytics">ABACUS</a><a class="r2-deck m" href="/app?wide=old">CLASSIC</a></nav><span class="r2-grow"></span>'
      + '<span class="r2-pill-s m" hidden></span><span class="r2-breaker m" hidden>BREAKER</span><span class="r2-age"><i class="r2-dot"></i><span class="r2-agew m"></span></span>'
      + '<button type="button" class="r2-q" data-r2-key aria-label="?"><span class="m">?</span></button></header>'
      + '<div class="r2w-alarm" hidden></div><div class="r2w-strip"></div><main class="r2w-cols"></main><div class="r2w-key" hidden></div>';
  }
  function section(name) { return root.querySelector('[data-w="' + name + '"]'); }
  function put(name, cards) {
    var s = section(name), body = s.querySelector('.r2w-body');
    s.hidden = !cards.length;
    body.textContent = '';
    cards.forEach(function (c) { body.appendChild(c); });
  }
  function cardsOf(words) { var t = document.createElement('template'); t.innerHTML = words; return [].slice.call(t.content.children); }
  /* The columns are filled in the order above; a section keeps its cards when it moves to another column. */
  function arrange() {
    var n = count();
    if (n === shape) return;
    shape = n;
    var old = {};
    cols.querySelectorAll('.r2w-sec').forEach(function (s) { old[s.getAttribute('data-w')] = s; });
    cols.style.gridTemplateColumns = 'repeat(' + n + ', minmax(0, 1fr))';
    cols.textContent = '';
    SHAPES[n].forEach(function (names) {
      var c = document.createElement('div'); c.className = 'r2w-col';
      names.forEach(function (name) {
        var s = old[name];
        if (!s) {
          s = document.createElement('section'); s.className = 'r2w-sec'; s.setAttribute('data-w', name); s.setAttribute('aria-label', TITLES[name]);
          s.innerHTML = '<h2 class="r2w-h m">' + TITLES[name] + '</h2><div class="r2w-body"></div>';
        }
        c.appendChild(s);
      });
      cols.appendChild(c);
    });
  }

  function paintHome() {
    var home = D.live.home, a = home && home.alarm && home.alarm.on ? home.alarm : null, band = root.querySelector('.r2w-alarm');
    if (!home || home.state !== 'ok') {
      strip.innerHTML = D.times(4, D.box('r2-call')) + D.times(9, D.box('r2-tile'));
      put('world', []);
    } else {
      var by = D.tileMap(home), six = D.inSession(home) && by.credit ? 'credit' : 'btc';
      strip.innerHTML = D.calls(home.calls || {}) + ['spx', 'ndx', 'rut', 'vix', 'tnx', six, 'oil', 'dxy', 'gold'].map(function (k) { return D.tile(k, by[k], home, !!a); }).join('');
      D.fitWords(strip);
      put('world', cardsOf(D.world(home)));
    }
    band.hidden = !a;
    band.innerHTML = a ? D.alarm(a) : '';
    D.header(root, home, true);
  }
  function paintScreen(name) {
    var d = D.live.screens[name], good = d && d.state === 'ok', cards = cardsOf(good ? D.PAINT[name](d) : D.empty(name)), to = PLACES[name];
    var present = {};
    if (d) Object.keys(d).forEach(function (k) { if (d[k] && typeof d[k] === 'object') present[k] = true; });
    D.live.present[name] = present;
    if (to.length > 1) { put(to[0], cards.slice(0, 1)); put(to[1], cards.slice(1)); }
    else put(to[0], cards);
  }

  function asleep() { return document.hidden || !html.classList.contains('r2w-on'); }
  function readHome() {
    if (asleep()) return;
    D.getJson('/api/phone/home').then(function (d) {
      if (!d || d.state !== 'ok') { D.header(root, D.live.home, true); return; }
      D.live.home = d; paintHome();
      ['sectors', 'rates'].forEach(function (n) { if (D.live.screens[n]) paintScreen(n); });      // both compare dates with last_session
    }, function () { D.header(root, D.live.home, true); });
  }
  function readScreen(name) {
    if (asleep() || Date.now() - (at[name] || 0) < D.SCREEN_MS - 2000) return;
    at[name] = Date.now();
    D.getJson('/api/phone/screen/' + name).then(function (d) {
      if (d && d.state === 'ok') { D.live.screens[name] = d; paintScreen(name); }
    }, function () {});
  }

  /* The ? sheet: every screen's own key, side by side, and one CLOSE. */
  function openKey() {
    var out = ['home'].concat(NAMES).map(function (n) { return cardsOf(D.key(n))[0].outerHTML; });
    if (window.r2Book) out.push(cardsOf(window.r2Book.key())[0].outerHTML);
    key.innerHTML = '<div class="r2w-keys">' + out.join('') + '</div><button type="button" class="r2-close m" data-r2-close>CLOSE</button>';
    key.hidden = false;
    html.classList.add('r2w-keyed');
  }
  function closeKey() { key.hidden = true; key.innerHTML = ''; html.classList.remove('r2w-keyed'); }

  function build() {
    root = document.createElement('div');
    root.id = 'r2'; root.className = 'r2-desk';
    root.innerHTML = shell();
    document.body.insertBefore(root, document.body.firstChild);
    strip = root.querySelector('.r2w-strip'); cols = root.querySelector('.r2w-cols'); key = root.querySelector('.r2w-key');
    arrange();
    paintHome();
    NAMES.forEach(paintScreen);
    root.addEventListener('click', function (e) {
      if (e.target.closest('[data-w-top]')) window.scrollTo(0, 0);
      else if (e.target.closest('[data-r2-key]')) { if (key.hidden) openKey(); else closeKey(); }
      else if (e.target.closest('[data-r2-close]')) closeKey();
      else if (e.target.closest('[data-w-old]')) location.hash = '#positions';
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !key.hidden) closeKey(); });
    window.addEventListener('resize', function () { arrange(); D.fitWords(strip); });
    if (document.fonts && document.fonts.load) document.fonts.load("20px 'Orbit'").then(function () { D.fitWords(strip); }, function () {});
    D.book({ root: function () { return root; }, column: function () { return section('book').querySelector('.r2w-body'); }, closeKey: closeKey });
    /* BOOK's file did not come: the column says so and leads to the older panel. A late one still draws over it. */
    setTimeout(function () {
      if (!window.r2Book) put('book', cardsOf('<section class="r2-card"><span class="r2-hd"><span class="r2-lb">BOOK</span><span class="r2-hr" style="color:#f5a524">no reading</span></span></section>'
        + '<button type="button" class="r2b-more m" data-w-old>POSITIONS</button>'));
    }, 9000);
    setInterval(readHome, D.HOME_MS);
    setInterval(function () { NAMES.forEach(readScreen); }, 15000);
    setInterval(function () { if (!asleep()) D.header(root, D.live.home, true); }, 5000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) { readHome(); NAMES.forEach(readScreen); } });
  }

  if (NARROW.matches) return;
  html.classList.add('r2w-on');
  build();
  readHome();
  NAMES.forEach(readScreen);
  window.r2Desk = { arrange: arrange };
})();

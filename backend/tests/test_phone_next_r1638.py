"""R-IV.1638 (build 33), R-IV.1640(e) and R-IV.1641(b): the phone's look at /app.

Source scans of the files as shipped -- no browser, no server:
  1. the loader sends the phone to phone-r2, the default, at plain /app, ?phone=v2 and ?phone=next;
     ?phone=old is the look before it (phone-v2), for that visit only: it stores nothing;
  2. the two new pins are consistent: one pin each in v2.html, the files exist, and the page's pin
     check watches them so a phone=next page reloads on a new version;
  3. (d)1: no sentence outside the ? key -- every string in phone-r2.js outside the KEY table that
     reads as words is a label from the drawings (listed here), and nothing says "coming soon";
  4. (d)2: nothing under 11 px; the tap targets are 44 px;
  5. (d)5: times in Mountain (America/Denver), written "MT";
  6. Home reads only /api/phone/home and each swipe only /api/phone/screen/<name>; no book read.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parents[2] / "frontend"
HTML = (FRONT / "v2.html").read_text(encoding="utf-8")
JS = (FRONT / "assets" / "phone-r2" / "phone-r2.js").read_text(encoding="utf-8")
CSS = (FRONT / "assets" / "phone-r2" / "phone-r2.css").read_text(encoding="utf-8")


def _loader() -> str:
    start = HTML.index("R-IV.1566(c): the phone view is the DEFAULT")
    return HTML[start:HTML.index("</script>", start)]


def _strip_js_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", src)


# ── 1. the loader ────────────────────────────────────────────────────────────────────────────

def test_the_new_look_is_the_default_and_old_is_the_look_before_it():
    ld = _loader()
    assert "var next = q !== 'old' && q !== 'mock';" in ld             # plain, v2 and next alike
    head = HTML[:HTML.index("<link")]
    assert "var next = ask !== 'old' && ask !== 'mock';" in head        # the head fetches the same one
    assert re.search(r"next \? '/assets/phone-r2/phone-r2\.css\?v=\d+' : '/assets/phone-v2/phone-v2\.css\?v=\d+'", ld)
    assert re.search(r"next \? '/assets/phone-r2/phone-r2\.js\?v=\d+' : '/assets/phone-v2/phone-v2\.js\?v=\d+'", ld)
    # the script still waits for its stylesheet, so the new screens are never shown unstyled
    assert ld.index("l.onload") < ld.index("phone-r2.js")


def test_old_is_never_stored():
    ld = _loader()
    puts = re.findall(r"put\(([^)]*)\)", ld)
    # the helper's own definition, and the one existing call for v2 / mock -- nothing for old
    assert [p for p in puts if p != "v"] == ["'new'"], puts
    assert re.search(r"if \(q === 'v2' \|\| q === 'mock'\) put\('new'\);", ld)
    assert "'old'" not in ld.replace("var next = q !== 'old' && q !== 'mock';", "")
    assert "localStorage" not in JS and "sessionStorage" not in JS


def test_the_look_before_it_is_loaded_in_one_place_only():
    ld = _loader()
    assert ld.count("/assets/phone-v2/phone-v2.css") == 1 and ld.count("/assets/phone-v2/phone-v2.js") == 1


def test_every_link_is_the_plain_address():
    assert "PREVIEW" not in JS and "phone=next" not in JS
    # the way to the classic page (R-IV.1641(b)3) is the only link with a word after the address
    assert JS.count('href="/app?phone=classic"') == 1 and JS.count('href="/app?') == 1
    starts = [m.end() for m in re.finditer(r'href="/app(?!\?)', JS)]
    assert len(starts) == 3, starts                                   # AGORA, STATER, ABACUS
    for i in starts:
        tail = JS[i:i + 60]
        assert re.match(r'[\w/]*"', tail), tail


def test_the_sheet_names_its_copy():
    """R-IV.1649(c)2: "v4, loaded Thu 7:12 AM" -- the running script's own pin, the page's load time, Mountain."""
    assert "document.currentScript" in JS and "window.pv2LoadedAt" in JS
    line = re.search(r"function versionLine\(\) \{ return (.*?); \}", JS).group(1)
    assert "'v' + PIN[1] + ', '" in line and "'loaded ' + MT_WD.format(LOADED) + ' ' + MT_HM.format(LOADED)" in line
    for fmt in ("MT_WD", "MT_HM"):
        assert re.search(r"var " + fmt + r" = new Intl\.DateTimeFormat\([^)]*timeZone: 'America/Denver'", JS), fmt
    sheet = JS[JS.index("function keyHtml"):JS.index("/* ── State, reads and painting")]
    assert sheet.count("versionLine()") == 1 and JS.count("versionLine()") == 2      # the sheet's foot only


# ── 2. pins ──────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("asset", ["phone-r2.js", "phone-r2.css"])
def test_one_pin_each_and_the_file_exists(asset):
    pins = re.findall(r"/assets/phone-r2/" + re.escape(asset) + r"\?v=(\d+)", HTML)
    assert pins and len(set(pins)) == 1, pins        # the loader and the head's preload: one pin
    assert int(pins[0]) >= 1
    assert (FRONT / "assets" / "phone-r2" / asset).is_file()
    # no other page pins it (only v2.html loads the phone)
    for page in FRONT.glob("*.html"):
        if page.name != "v2.html":
            assert "phone-r2" not in page.read_text(encoding="utf-8"), page.name


def test_the_pin_check_watches_the_new_pins():
    res = re.search(r"var RES = \[(.*?)\];", HTML, flags=re.S).group(1)
    assert r"/phone-r2\.js\?v=(\d+)/" in res and r"/phone-r2\.css\?v=(\d+)/" in res
    # every pattern in the list matches the page as served, or sig() would return null
    for pat in re.findall(r"/((?:[^/\\]|\\.)+)/", res):
        assert re.search(pat.replace("\\/", "/"), HTML), pat


# ── 3. no sentence outside the ? key ─────────────────────────────────────────────────────────

#: The words the drawings themselves print, as labels (R-IV.1638(d)1). A literal of three or more
#: words outside the KEY table must be one of these.
LABELS = {
    "IF IT OPENED NOW", "WHO MOVES THE TIDE", "WHAT EACH DAY COSTS", "ABOVE THEIR AVERAGE",
    "CHEAPEST AND DEAREST OPTIONS", "EVERYTHING ELSE", "since the close", "20 days vs SPY",
    "A NORMAL DAY", "HOW TO READ", "notable, no side", "up, bullish", "down, bearish", "late or missing",
    "Half day, closes", "- - month ago", "SLOW READS", "AGORA STATER ABACUS BOOK", "FALLING TOO",
    "INSIDE YESTERDAY", "ABOVE YESTERDAY", "BELOW YESTERDAY", "PREMIUM SELLING",
    "last session",                                         # R-IV.1661: the navy bar's name, it was "yesterday"
    "VALUE, LAST FIVE DAYS",                                # R-IV.1674, as drawn
}


def _outside_key(src: str) -> str:
    a = src.index("var KEY = {")
    b = src.index("var COLOURS")
    return src[:a] + src[b:]


def _words(lit: str) -> list:
    t = re.sub(r"<[^>]*>?", " ", lit)                       # whole and cut tags
    t = re.sub(r"[\w-]+=\"[^\"]*\"?", " ", t)              # attributes
    t = re.sub(r"[\w-]+:[^;'\"]*;", " ", t)                # inline css
    t = re.sub(r"&\w+;", " ", t)
    t = re.sub(r"\[[^\]]*\]", " ", t)                    # css attribute selectors
    return [w for w in t.split() if re.search(r"[A-Za-z]{2}", w)]


def test_no_sentence_outside_the_key():
    src = _strip_js_comments(_outside_key(JS))
    bad = []
    for lit in re.findall(r"'((?:[^'\\\n]|\\.)*)'", src):
        ws = _words(lit)
        if len(ws) < 3:
            continue
        phrase = " ".join(ws)
        if not any(lb in phrase or phrase in lb for lb in LABELS):
            bad.append(phrase)
    assert not bad, bad


def test_the_key_covers_every_screen_and_ends_in_close():
    for name in ("home", "futures", "flow", "sectors", "rates", "vol", "levels", "next"):
        title = {"futures": "MARKETS"}.get(name, name.upper())             # R-IV.1690: its address kept the old name
        assert re.search(r"\b%s: \{ title: 'HOW TO READ %s'" % (name, title), JS), name
    assert ">CLOSE</button>" in JS


@pytest.mark.parametrize("phrase", ["coming soon", "Coming soon", "Not wired", "Loading", "Sample", "MOCK"])
def test_no_placeholder_words(phrase):
    assert phrase not in _strip_js_comments(JS)


# ── 4. sizes ─────────────────────────────────────────────────────────────────────────────────

def test_nothing_under_11px():
    sizes = [int(x) for x in re.findall(r"font(?:-size)?:\s*(?:\d+\s+)?(\d+)px", CSS + _strip_js_comments(JS))]
    sizes += [int(x) for x in re.findall(r"font:\s*\d+\s+(\d+)px", CSS)]
    assert sizes and min(sizes) >= 11, sorted(set(sizes))


@pytest.mark.parametrize("cls", [".r2-pill", ".r2-q", ".r2-book", ".r2-strip", ".r2-close", ".r2-deck", ".r2-brand"])
def test_tap_targets_are_44px(cls):
    m = re.search(r"#r2 " + re.escape(cls) + r" \{([^}]*)\}", CSS)
    assert m, cls
    h = re.search(r"min-height:\s*(\d+)px", m.group(1))
    assert h and int(h.group(1)) >= 44, (cls, m.group(1))


# ── 5. Mountain time ─────────────────────────────────────────────────────────────────────────

def test_times_are_mountain():
    assert "timeZone: 'America/Denver'" in JS
    assert "' MT'" in JS
    # every clock time drawn goes through the Denver formatter or the ET-to-MT conversion
    assert not re.search(r"timeZone: 'America/New_York', hour", JS)


# ── 6. reads ─────────────────────────────────────────────────────────────────────────────────

def test_only_the_phone_reads():
    calls = re.findall(r"getJson\(([^)]*)\)", JS)
    assert sorted(set(calls)) == sorted({"'/api/phone/home'", "'/api/phone/screen/' + name", "u"}), calls
    for word in ("unified_positions", "/v2/positions", "balances", "hub_get_positions", "/api/portfolio"):
        assert word not in JS, word

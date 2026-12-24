"""R-IV.1652: nothing of the desktop's, and no outside site, holds up the phone's first picture.

A browser draws nothing until every stylesheet in the head that applies has come. Two of the page's
eight come from other companies' servers. These pin the page's side of the cure; the browser script
tests/test_r1652_phone_first_paint.py watches it work.
"""
import hashlib
import pathlib
import re

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend"
HTML = (FRONTEND / "v2.html").read_text(encoding="utf-8")
HEAD, BODY = HTML.split("</head>", 1)
LOOK_JS = (FRONTEND / "assets" / "phone-r2" / "phone-r2.js").read_text(encoding="utf-8")
LOOK_CSS = (FRONTEND / "assets" / "phone-r2" / "phone-r2.css").read_text(encoding="utf-8")
DECIDER = "window.pv2DeskStyles = function"


def _sheets():
    return re.findall(r"<link\b[^>]*rel=\"stylesheet\"[^>]*>", HEAD)


def test_every_stylesheet_in_the_head_waits_on_a_phone():
    sheets = _sheets()
    assert len(sheets) >= 8
    for tag in sheets:
        assert 'media="(min-width: 769px)"' in tag and " data-desk" in tag, tag


def test_the_script_that_applies_them_comes_after_the_last_of_them():
    assert HEAD.count(DECIDER) == 1 and DECIDER not in BODY
    assert HEAD.index(DECIDER) > max(HEAD.index(tag) for tag in _sheets())


def test_a_wide_window_applies_them_at_once_and_hides_nothing():
    script = HEAD[HEAD.index("R-IV.1652: NOTHING OF THE DESKTOP'S"):]
    wide = script.index("if (!window.matchMedia('(max-width: 768px)').matches) { apply(); return; }")
    assert wide < script.index("classList.add('pv2-wait')")


def test_the_page_is_never_hidden_for_good():
    script = HEAD[HEAD.index("R-IV.1652: NOTHING OF THE DESKTOP'S"):]
    assert "setTimeout(window.pv2DeskStyles, 8000)" in script
    assert "setTimeout(show, 3000)" in script


def test_homes_first_answer_is_asked_for_only_where_the_new_look_opens():
    ask = HEAD.index("window.pv2FirstHome = fetch('/api/phone/home'")
    held = HEAD.index("if (!window.pv2PhoneHeld()) return;")
    only_next = HEAD.index("if (!next) return;")
    assert held < only_next < ask
    assert "credentials: 'same-origin'" in HEAD[ask:ask + 120]


def test_the_look_uses_that_answer_once_and_not_when_it_is_old():
    assert LOOK_JS.count("window.pv2FirstHome = null;") == 1
    assert "Date.now() - window.pv2FirstHomeAt < HOME_MS" in LOOK_JS


def test_the_desktop_styles_follow_a_good_answer_and_a_bad_one():
    read = LOOK_JS[LOOK_JS.index("  function readHome() {"):LOOK_JS.index("  function readScreen(")]
    assert read.count("deskStyles();") == 2


def test_the_letters_are_our_own_copy_with_their_licence():
    look = FRONTEND / "assets" / "phone-r2"
    font = (look / "orbit-latin.woff2").read_bytes()
    assert font[:4] == b"wOF2" and len(font) < 20_000
    assert hashlib.sha256(font).hexdigest() == "1b030de9086b92bd1a556d648af9cd45cc79eec9c273ad66e41320e7512c7157"
    assert "SIL Open Font License, Version 1.1" in (look / "orbit-LICENSE.txt").read_text(encoding="utf-8")
    url = "/assets/phone-r2/orbit-latin.woff2"
    assert url in LOOK_CSS and "pre('%s', 'font')" % url in HEAD
    assert "http" not in re.sub(r"/\*.*?\*/", "", LOOK_CSS, flags=re.S), "the look's stylesheet asks no other site"

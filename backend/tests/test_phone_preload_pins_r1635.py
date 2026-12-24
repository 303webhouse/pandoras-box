"""Build 32 (R-IV.1635(f)1/4): v2.html's head preloads the phone's script and style, from an inline
script, only when the phone view will open. A preload whose ?v= differs from the loader's is fetched
for nothing and the loader then fetches the real one, so the two pins must be the same number -- for
phone-v2 and for the new look (?phone=next). ?phone=classic / ?phone=peek must preload nothing
(R-IV.1607(b): the old page fetches no phone file), so the preload sits behind pv2PhoneHeld()."""
import os
import re

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "frontend")
HTML = open(os.path.join(FRONTEND, "v2.html"), encoding="utf-8").read()

PRE = re.compile(r"pre\(next \? '(/assets/phone-r2/[^'?]+)\?v=(\d+)' : '(/assets/phone-v2/[^'?]+)\?v=(\d+)'")


def _preloads():
    out = []
    for m in PRE.finditer(HTML):
        out += [(m.group(1), m.group(2)), (m.group(3), m.group(4))]
    return out


def test_the_head_preloads_both_phone_files_for_both_looks():
    assert {p for p, _ in _preloads()} == {"/assets/phone-v2/phone-v2.js", "/assets/phone-v2/phone-v2.css",
                                           "/assets/phone-r2/phone-r2.js", "/assets/phone-r2/phone-r2.css"}


def test_each_preload_pin_equals_the_loaders_pin():
    for path, pin in _preloads():
        uses = set(re.findall(r"""['"]%s\?v=(\d+)['"]""" % re.escape(path), HTML))
        assert uses == {pin}, (path, pin, uses)


def test_the_preload_runs_only_when_the_phone_view_will_open():
    head = HTML.split("</head>")[0]
    block = head[head.index("R-IV.1635(f)4"):]
    assert block.index("if (!window.pv2PhoneHeld()) return;") < block.index("pre(next")
    assert head.index("window.pv2PhoneHeld = function") < head.index("R-IV.1635(f)4")
    assert not re.search(r'<link rel="preload"[^>]*phone-(v2|r2)', HTML)

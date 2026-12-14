"""R-IV.1595(e): the nightly export runs from the detached worktree C:\\th-nightly, which has no
.mcp.json (it is gitignored). Each export script's _pg_dsn reads the file named by
PANDORA_MCP_JSON, and falls back to today's path when the variable is unset or empty (Railway's
'' rule: `or`, never a two-argument default). No copy of the secret file is made.
"""
from __future__ import annotations

import builtins
import importlib.util
import io
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

FAKE_URL = "postgresql://u:p@example.invalid:5432/db"  # secret-scan: allow invented test value
SCRIPTS = {
    "f_export": ("scripts/f_export.py", r"C:\trading-hub\.mcp.json"),
    "f_export_gate": ("scripts/f_export_gate.py", None),
    "f_export_bars": ("scripts/f_export_bars.py", None),
}


def _load(name, rel):
    spec = importlib.util.spec_from_file_location("_mcp_path_" + name, str(_REPO / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _default_path(mod, fixed):
    return fixed or str(Path(mod.REPO) / ".mcp.json")


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_variable_names_the_file(name, tmp_path, monkeypatch):
    mod = _load(name, SCRIPTS[name][0])
    cfg = tmp_path / "elsewhere.json"
    cfg.write_text('{"mcpServers": {"postgres": {"args": ["%s"]}}}' % FAKE_URL, encoding="utf-8")
    monkeypatch.setenv("PANDORA_MCP_JSON", str(cfg))
    assert mod._pg_dsn() == FAKE_URL


@pytest.mark.parametrize("unset", [True, False])
@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_unset_or_empty_falls_back_to_todays_path(name, unset, monkeypatch):
    mod = _load(name, SCRIPTS[name][0])
    if unset:
        monkeypatch.delenv("PANDORA_MCP_JSON", raising=False)
    else:
        monkeypatch.setenv("PANDORA_MCP_JSON", "")
    opened = []
    real_open = builtins.open

    def spy(path, *a, **k):
        if str(path).endswith(".mcp.json"):
            opened.append(str(path))
            return io.StringIO('"%s"' % FAKE_URL)
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, "open", spy)
    assert mod._pg_dsn() == FAKE_URL
    assert opened == [_default_path(mod, SCRIPTS[name][1])]

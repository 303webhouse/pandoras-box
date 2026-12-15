"""R-IV.1620(b)1: the completeness map's key lookup runs the Railway CLI in the folder of
PANDORA_MCP_JSON. The CLI finds its project from the folder it runs in, and only the clone is
linked: run from C:\\th-nightly it found no project, the key came back empty, and every DATE row
of the 12-14 night read COMPLETENESS_UNKNOWN. Unset or empty keeps today's working folder. The
key is never printed.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

FAKE_KEY = "invented-key-0000"  # secret-scan: allow invented test value


def _load():
    spec = importlib.util.spec_from_file_location("_r1620_f_export", str(_REPO / "scripts/f_export.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def rig(tmp_path, monkeypatch):
    mod = _load()
    appdata = tmp_path / "appdata"
    (appdata / "npm").mkdir(parents=True)
    (appdata / "npm" / "railway.cmd").write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("PIVOT_API_KEY", raising=False)
    calls, headers = [], []

    def fake_run(args, **kw):
        calls.append(kw.get("cwd"))
        return subprocess.CompletedProcess(args, 0, stdout="OTHER=x\nPIVOT_API_KEY=%s\n" % FAKE_KEY, stderr="")

    def fake_urlopen(req, timeout=None):
        headers.append(req.get_header("X-api-key"))
        body = {"by_session_date": {"2026-12-14": {"b1": ["SPY", "QQQ"]}}}
        return _Resp(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return mod, calls, headers, tmp_path


def test_the_cli_runs_in_the_folder_of_the_mcp_file(rig, monkeypatch, capsys):
    mod, calls, headers, tmp_path = rig
    clone = tmp_path / "clone"
    clone.mkdir()
    monkeypatch.setenv("PANDORA_MCP_JSON", str(clone / ".mcp.json"))
    out = mod._completeness_map()
    assert calls == [str(clone)]
    assert headers == [FAKE_KEY]
    assert out == {("SPY", "2026-12-14"): "b1", ("QQQ", "2026-12-14"): "b1"}
    assert FAKE_KEY not in capsys.readouterr().out


@pytest.mark.parametrize("unset", [True, False])
def test_unset_or_empty_keeps_todays_folder(rig, monkeypatch, unset):
    mod, calls, _, _ = rig
    if unset:
        monkeypatch.delenv("PANDORA_MCP_JSON", raising=False)
    else:
        monkeypatch.setenv("PANDORA_MCP_JSON", "")
    mod._completeness_map()
    assert calls == [None]


def test_a_key_in_the_environment_never_runs_the_cli(rig, monkeypatch):
    mod, calls, headers, tmp_path = rig
    monkeypatch.setenv("PIVOT_API_KEY", FAKE_KEY)
    monkeypatch.setenv("PANDORA_MCP_JSON", str(tmp_path / ".mcp.json"))
    mod._completeness_map()
    assert calls == [] and headers == [FAKE_KEY]


def test_a_failed_cli_still_reads_unknown_and_prints_no_key(rig, monkeypatch, capsys):
    mod, _, headers, tmp_path = rig

    def boom(args, **kw):
        raise FileNotFoundError("no such folder")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setenv("PANDORA_MCP_JSON", str(tmp_path / "missing" / ".mcp.json"))
    assert mod._completeness_map() == {}
    printed = capsys.readouterr().out
    assert "COMPLETENESS_UNKNOWN" in printed and FAKE_KEY not in printed
    assert headers == []


def test_the_change_is_inside_the_key_lookup_only():
    import ast
    src = (_REPO / "scripts/f_export.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_completeness_map")
    body = ast.unparse(fn)
    assert "cwd=linked" in body and "PANDORA_MCP_JSON" in body
    assert src.count("cwd=linked") == 1

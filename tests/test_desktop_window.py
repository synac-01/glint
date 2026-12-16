"""The program window (windows/desktop.py) never sends the user to Edge unless the window truly cannot start:
one window only, a second launch brings it forward, an engine failure retries once before the Edge fallback."""
import ctypes
import importlib
import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


class Win:
    def __init__(self, exists=False, hwnd=1234):
        self.exists, self.hwnd, self.calls = exists, hwnd, []
        self.kernel32 = types.SimpleNamespace(CreateMutexW=lambda *a: self.calls.append("mutex") or 1,
                                              GetLastError=lambda: 183 if self.exists else 0)
        self.user32 = types.SimpleNamespace(FindWindowW=lambda *a: self.hwnd,
                                            ShowWindow=lambda *a: self.calls.append("restore"),
                                            SetForegroundWindow=lambda *a: self.calls.append("front"))
        self.shell32 = types.SimpleNamespace(SetCurrentProcessExplicitAppUserModelID=lambda *a: None)


@pytest.fixture
def desk(monkeypatch, tmp_path):
    def make(exists=False, fail=False, retry=False):
        win, started, popen = Win(exists), [], []
        fake = types.SimpleNamespace(settings={}, create_window=lambda *a, **k: None)

        def start(**k):
            if fail:
                raise RuntimeError("WebView2 could not start")
            started.append(k)
        fake.start = start
        monkeypatch.setitem(sys.modules, "webview", fake)
        monkeypatch.setattr(sys, "executable", sys.executable)          # main() changes it for the window icon
        monkeypatch.setattr(ctypes, "windll", win, raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        if retry:
            monkeypatch.setenv("GLINT_WINDOW_RETRY", "1")
        else:
            monkeypatch.delenv("GLINT_WINDOW_RETRY", raising=False)
        sys.path.insert(0, str(ROOT / "windows"))
        import desktop
        importlib.reload(desktop)
        monkeypatch.setattr(desktop, "ROOT", tmp_path)
        monkeypatch.setattr(desktop.subprocess, "Popen", lambda cmd, **k: popen.append((cmd, k)))
        monkeypatch.setattr(desktop, "port", lambda: 8080)
        desktop.main()
        return types.SimpleNamespace(win=win, started=started, popen=popen, settings=fake.settings, log=tmp_path / "data" / "window.log")
    yield make
    sys.path.remove(str(ROOT / "windows"))


def test_first_launch_opens_the_program_window_not_edge(desk):
    r = desk()
    assert len(r.started) == 1 and not r.popen
    ua = r.started[0]["user_agent"]
    page_js = (ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    assert re.search(r"pywebview|Glint InvoiceDesk", ua, re.I) and "pywebview|Glint InvoiceDesk" in page_js
    assert r.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] and r.settings["ALLOW_DOWNLOADS"]


def test_second_launch_brings_the_open_window_forward(desk):
    r = desk(exists=True)
    assert not r.started and not r.popen and r.win.calls[-2:] == ["restore", "front"]


def test_engine_failure_retries_the_window_before_any_edge(desk):
    r = desk(fail=True)
    (cmd, kw), = r.popen
    assert "msedge" not in " ".join(cmd) and cmd[-1].endswith("desktop.py") and kw["env"]["GLINT_WINDOW_RETRY"] == "1"
    assert "python" in Path(cmd[0]).name.lower()                    # the app's Python, never the launcher or Edge
    assert "WebView2 could not start" in r.log.read_text()


def test_retry_skips_the_lock_and_only_then_falls_back_to_edge(desk):
    r = desk(fail=True, retry=True, exists=True)       # parent still holds the lock: the retry must not exit
    assert "mutex" not in r.win.calls
    (cmd, _), = r.popen
    assert "msedge" in cmd and any(a.startswith("--app=http://localhost:8080") for a in cmd)
    assert "could not start twice" in r.log.read_text()

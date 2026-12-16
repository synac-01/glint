"""Glint InvoiceDesk's own program window (started by Glint InvoiceDesk.exe once the server is running).

The pages are drawn by Windows' built-in web engine (WebView2) inside this program's window: no browser,
no address bar. If that engine cannot start, the app opens in an Edge app window instead."""
import configparser
import ctypes
import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_VENV_PYW = ROOT / "venv" / "Scripts" / "pythonw.exe"
PYTHONW = str(_VENV_PYW) if _VENV_PYW.exists() else sys.executable   # the installed app's own Python


def port():
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "config.ini", encoding="utf-8")
    return cfg.getint("server", "port", fallback=8080)


def _agent():
    """Marks the program window, so the pages keep InvoiceDesk links inside it instead of handing them to Edge."""
    return ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120 Safari/537.36 Edg/120 GlintInvoiceDesk pywebview")


def _already_open():
    """One program window: opening InvoiceDesk again brings the open window to the front instead of a second copy."""
    k = ctypes.windll.kernel32
    k.CreateMutexW(None, False, "Local\\GlintInvoiceDeskWindow")
    if k.GetLastError() != 183:                 # ERROR_ALREADY_EXISTS
        return False
    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, "Glint InvoiceDesk")
    if hwnd:
        u.ShowWindow(hwnd, 9)                   # SW_RESTORE
        u.SetForegroundWindow(hwnd)
    return True


def _log(text):
    (ROOT / "data").mkdir(exist_ok=True)
    with open(ROOT / "data" / "window.log", "a", encoding="utf-8") as f:
        f.write(text + "\n")


def main():
    url = f"http://localhost:{port()}/"
    retry = os.environ.get("GLINT_WINDOW_RETRY") == "1"
    try:
        if not retry and _already_open():       # the retry is started by us while we still hold the lock
            return
    except Exception:
        pass                                    # not on Windows / no mutex: just open a window
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GlintCosmetics.InvoiceDesk")  # own taskbar icon
        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True              # Excel reports and Tally XML: Save dialog
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        sys.executable = str(ROOT / "Glint InvoiceDesk.exe")    # pywebview takes the window icon from this file
        webview.create_window("Glint InvoiceDesk", url, width=1440, height=900, min_size=(1024, 640), text_select=True)
        webview.start(gui="edgechromium", private_mode=False, user_agent=_agent(),
                      storage_path=str(Path(os.environ.get("LOCALAPPDATA", ROOT)) / "Glint InvoiceDesk"
                                       / ("window2" if retry else "window")))
    except Exception:
        _log(traceback.format_exc())
        if not retry:                           # e.g. a damaged window profile: try once more with a fresh one
            _log("Retrying the program window with a fresh profile")
            subprocess.Popen([PYTHONW, str(Path(__file__).resolve())], env=dict(os.environ, GLINT_WINDOW_RETRY="1"),
                             creationflags=0x08000000)
            return
        _log("Program window could not start twice: opening an Edge app window instead")
        profile = Path(os.environ.get("LOCALAPPDATA", ROOT)) / "Glint InvoiceDesk"
        subprocess.Popen(["cmd", "/c", "start", "", "msedge", f"--app={url}", f"--user-data-dir={profile}",
                          "--no-first-run", "--window-size=1440,900"], creationflags=0x08000000)


if __name__ == "__main__":
    main()

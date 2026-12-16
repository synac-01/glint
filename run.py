"""Starts the Invoice Automation server. Double-click start_server.bat instead of running this directly."""
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
if sys.stdout is None:  # started by Glint InvoiceDesk.exe (pythonw): no console, so log to a file
    (ROOT / "data").mkdir(exist_ok=True)
    sys.stdout = sys.stderr = open(ROOT / "data" / "server.log", "a", encoding="utf-8", buffering=1)

import uvicorn  # noqa: E402

from app import config  # noqa: E402

if __name__ == "__main__":
    host = config.get("server", "host", "0.0.0.0")
    port = config.get_int("server", "port", 8080)
    name = socket.gethostname()
    print("=" * 64)
    print("  Purchase Invoice Automation is running.")
    print(f"  On this PC:        http://localhost:{port}")
    print(f"  From other PCs:    http://{name}:{port}")
    try:
        print(f"                     http://{socket.gethostbyname(name)}:{port}")
    except OSError:
        pass
    print("  Keep this window open (minimise it). Close it to stop the server.")
    print("=" * 64)
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")

"""
Desktop entry point.

Bundled by PyInstaller into a single RecallReach.exe so a teammate can run the
application without installing Python. It is a thin wrapper: it works out where
to put the database, starts the same Uvicorn server the source install runs, and
opens a browser.

Two things differ from `python -m uvicorn`:

  * Data lives next to the executable, not next to the source. A frozen app has
    no writable package directory, and users expect the database to sit beside
    the .exe they double-clicked.
  * The console stays open and prints the sign-in credentials. A GUI-less window
    that vanishes is indistinguishable from a crash.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path


def base_dir() -> Path:
    """Folder the user actually launched, whether frozen or from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def bundled_dir() -> Path:
    """Where PyInstaller unpacked read-only assets (frontend, samples)."""
    return Path(getattr(sys, "_MEIPASS", base_dir()))


def free_port(preferred: int = 8000) -> int:
    """Use 8000 unless something already has it; never fail on a busy port."""
    for port in [preferred] + list(range(8001, 8020)):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return 0


def main() -> int:
    root = base_dir()
    data = root / "data"
    data.mkdir(exist_ok=True)

    # backend/db.py resolves its SQLite path relative to the package; point it
    # at the folder beside the executable instead.
    os.environ.setdefault("RECALLREACH_DATA", str(data))

    bundle = bundled_dir()
    sys.path.insert(0, str(bundle / "backend"))

    port = free_port()
    url = f"http://127.0.0.1:{port}"

    print("=" * 66)
    print("  RecallReach — CDSCO batch monitoring")
    print("=" * 66)
    print(f"  data folder : {data}")
    print(f"  opening     : {url}")
    print("  first run pulls the CDSCO feed - about 15 seconds")
    print("  the page may show an empty shelf until that finishes")
    print("=" * 66, flush=True)

    def open_browser() -> None:
        for _ in range(60):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    webbrowser.open(url)
                    return
            time.sleep(0.5)

    threading.Thread(target=open_browser, daemon=True).start()

    import uvicorn
    from main import app          # noqa: E402  (path set above)

    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    except KeyboardInterrupt:
        pass
    print("\n  RecallReach stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

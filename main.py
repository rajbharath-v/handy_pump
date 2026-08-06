"""
main.py

The single entry point for the whole app.

What it does:
1. Starts the FastAPI backend (uvicorn) in a background thread
2. Opens a pywebview window pointed at that server - this is what makes
   the app look like a real desktop program instead of a browser tab
   (no address bar, no tabs)

Run with: python main.py
"""

import logging
import threading
import time
import traceback
import uvicorn
import webview
import sys
import os
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "backend"))


# --- Logging: set up FIRST, before anything else runs --------------------
# The shipped client build runs windowed (console=False in
# PrecisionPumpControl.spec) - on Windows that can leave sys.stdout/stderr
# as None, meaning a bare print() doesn't just "go nowhere", it can raise
# AttributeError and silently kill whatever called it. app.py's build_pump()
# used to rely on print() for its own connection diagnostics - if that
# theory is right, those prints were themselves crashing the backend thread
# before ever reaching the real Modbus connection attempt, with nothing
# visible anywhere to say so. Logging to a real FILE sidesteps the question
# entirely - it's plain file I/O, independent of whether a console exists.
def _log_dir() -> Path:
    if getattr(sys, "frozen", False):
        program_data = os.environ.get("PROGRAMDATA")
        base = Path(program_data) / "Precision Pump Control" if program_data else Path(sys.executable).parent
    else:
        base = Path(__file__).parent / "backend"
    return base


LOG_PATH = _log_dir() / "debug.log"


def _setup_logging():
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handlers = [logging.FileHandler(str(LOG_PATH), encoding="utf-8")]
        # Also echo to the console when one genuinely exists (dev mode via
        # VS Code/a terminal) - StreamHandler defaults to sys.stderr, which
        # would itself raise if stderr is None, so this is guarded the same
        # way as the print() problem above rather than assumed safe.
        if sys.stderr is not None:
            handlers.append(logging.StreamHandler())
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            handlers=handlers,
        )
        logging.info("=== Precision Pump Control starting (frozen=%s) ===", getattr(sys, "frozen", False))
    except Exception:
        pass  # logging setup itself must never be able to crash the app


_setup_logging()


def _log_thread_exception(args):
    """Installed as threading.excepthook below - without this, an uncaught
    exception on the background server thread (e.g. `from app import app`
    failing, or uvicorn.run() itself raising) just kills that thread
    silently. In a console build that at least prints a traceback; in this
    windowed build it previously vanished completely - the app would just
    sit there never connecting to anything, with no way to tell why."""
    logging.error(
        "Uncaught exception in thread %r:\n%s",
        args.thread.name if args.thread else "?",
        "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
    )


threading.excepthook = _log_thread_exception


def run_server():
    try:
        from app import app  # backend/app.py
        uvicorn.run(app, host="127.0.0.1", port=8756, log_level="warning")
    except Exception:
        logging.exception("run_server() failed to start")
        raise  # still let threading.excepthook log it too, and keep the thread's normal death behavior


if __name__ == "__main__":
    import urllib.request
    import urllib.error

    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    # Poll for the server actually being up instead of guessing a fixed
    # delay - a bundled .exe's first launch has to self-extract and import
    # everything from scratch, which can take much longer on a different
    # (or first-run/slower) machine than the 1s that worked in development,
    # causing "127.0.0.1 refused to connect" if the window opens too early.
    for _ in range(60):  # up to ~30s, checked every 0.5s
        try:
            urllib.request.urlopen("http://127.0.0.1:8756", timeout=0.5)
            break
        except Exception:
            # ANY failure here just means "not ready yet" - this is a pure
            # readiness poll, not a real request, so there's no exception
            # type that should ever be allowed to escape it. This used to
            # only catch (urllib.error.URLError, ConnectionError), which
            # missed socket.timeout/TimeoutError specifically - raised when
            # the TCP connection itself succeeds (the OS silently accepts
            # it into the listen backlog) but the server hasn't gotten far
            # enough to actually answer within urlopen's own 0.5s timeout
            # (e.g. while build_pump() is still busy retrying a slow
            # Modbus handshake during app.py's own import, before
            # uvicorn.run() is even listening in earnest). TimeoutError is
            # a SIBLING of ConnectionError under OSError, not a subclass of
            # it, so the old except clause let it straight through -
            # crashing the whole bundled .exe with an "Unhandled exception
            # in script" dialog on first launch instead of just trying
            # again like every other "not up yet" case already did.
            time.sleep(0.5)
    webview.create_window(
        "Precision Pump Control",
        "http://127.0.0.1:8756",
        width=1100,
        height=760,
        min_size=(900, 650),
    )
    webview.start()

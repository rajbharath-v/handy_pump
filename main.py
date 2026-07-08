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

import threading
import time
import uvicorn
import webview
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "backend"))


def run_server():
    from app import app  # backend/app.py
    uvicorn.run(app, host="127.0.0.1", port=8756, log_level="warning")


if __name__ == "__main__":
    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    time.sleep(1)  # give uvicorn a moment to start before opening the window

    webview.create_window(
        "Pump HMI Pro",
        "http://127.0.0.1:8756",
        width=1100,
        height=760,
        min_size=(900, 650),
    )
    webview.start()

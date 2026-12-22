#!/usr/bin/env python3
"""Start labukDB Lab on this computer only and open it in the browser. Works on Windows, macOS and Linux: run `python start.py`."""
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

BACKEND = Path(__file__).resolve().parent / "backend"
PORT = 8330


def venv_python():
    for p in (BACKEND / ".venv" / "Scripts" / "python.exe", BACKEND / ".venv" / "bin" / "python"):
        if p.exists():
            return str(p)
    sys.exit("The Python environment is not set up yet. See the setup steps in README.md.")


def run(args):
    """Run the backend's Python, and wait for it to finish even after Ctrl+C, so it can stop labukDB cleanly."""
    child = subprocess.Popen([venv_python(), *args], cwd=BACKEND, env=os.environ | {"PYTHONIOENCODING": "utf8"})
    while True:
        try:
            return child.wait()
        except KeyboardInterrupt:
            pass  # the child got Ctrl+C too and is shutting down


def open_when_ready(url):
    for _ in range(120):
        try:
            urllib.request.urlopen(url, timeout=1)
            webbrowser.open(url)
            return
        except OSError:
            time.sleep(0.5)


if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}"
    if "--no-browser" not in sys.argv:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    print(f"labukDB Lab is starting on {url}. Press Ctrl+C to stop it.")
    sys.exit(run(["-m", "uvicorn", "labukdb_lab.main:app", "--host", "127.0.0.1", "--port", str(PORT)]))

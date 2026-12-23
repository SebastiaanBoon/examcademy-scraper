import os
import socket
import subprocess
import sys
import time
import urllib.request

APP = os.path.join(os.path.dirname(__file__), "..", "Practice Exam", "app.py")


def test_favicon_is_served(exam):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", APP, "--server.port", str(port),
         "--server.address", "127.0.0.1", "--server.headless", "true", "--server.fileWatcherType", "none"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        url = f"http://127.0.0.1:{port}"
        for _ in range(120):
            try:
                urllib.request.urlopen(url + "/_stcore/health", timeout=1)
                break
            except OSError:
                time.sleep(0.5)
        assert urllib.request.urlopen(url + "/favicon.png", timeout=10).status == 200
    finally:
        proc.terminate()
        proc.wait(timeout=20)

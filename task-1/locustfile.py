"""
Locust load test for the single-node file server.

Provides four separate HttpUser classes, one per file size:
  - File1kbUser   -> GET /files/1kb.bin
  - File100kbUser -> GET /files/100kb.bin
  - File1mbUser   -> GET /files/1mb.bin
  - File10mbUser  -> GET /files/10mb.bin

Usage:
  Web UI  : locust -f locustfile.py --host http://127.0.0.1:3001
            (pick the user class in the Web UI at http://127.0.0.1:8089)
  Headless: TARGET_FILE=1mb.bin locust -f locustfile.py --headless -u 200 -r 200 \
            --run-time 60s --host http://127.0.0.1:3001 --csv stats

The gap between requests is kept minimal (between 0.01 and 0.05 s) to
approximate a constant concurrency L on the server (Little's Law regime).
Connection errors / timeouts / dropped transfers are reported as failures by
Locust and thus captured by the failure CSV.
"""

import os

from locust import HttpUser, between, task
from urllib3 import PoolManager

FILES = {
    "1kb.bin": "File1kbUser",
    "100kb.bin": "File100kbUser",
    "1mb.bin": "File1mbUser",
    "10mb.bin": "File10mbUser",
}

# connect timeout 10s, read timeout 120s (large file streaming under load)
REQUEST_TIMEOUT = (10.0, 120.0)

# By default Locust instructs requests to use a single PoolManager whose urllib3
# HTTP pool defaults to only 10 connections shared by ALL users — under 200 VU that
# serializes every user on a handful of sockets and hides the true server behavior.
# We give each Virtual User its own keep-alive connection (L = 200 real sockets),
# which is the honest modelling of 200 concurrent clients.
POOL = PoolManager(maxsize=500, retries=False)


def _make_user(user_name: str, target_file: str) -> type[HttpUser]:
    """Factory producing a dedicated HttpUser class for one target file."""

    class _FileUser(HttpUser):
        wait_time = between(0.01, 0.05)
        pool_manager = POOL

        @task
        def download(self) -> None:
            self.client.get(f"/files/{target_file}", timeout=REQUEST_TIMEOUT)

    _FileUser.__name__ = user_name
    _FileUser.__qualname__ = user_name
    return _FileUser


File1kbUser = _make_user("File1kbUser", "1kb.bin")
File100kbUser = _make_user("File100kbUser", "100kb.bin")
File1mbUser = _make_user("File1mbUser", "1mb.bin")
File10mbUser = _make_user("File10mbUser", "10mb.bin")

TARGET_FILE = os.getenv("TARGET_FILE", "").strip().lower()
if TARGET_FILE:
    if TARGET_FILE not in FILES:
        raise SystemExit(
            f"TARGET_FILE '{TARGET_FILE}' not supported. Choose from: {', '.join(FILES)}"
        )
    for user_name in FILES:
        # NB: must not bind any module-level name to a User class here or
        # locust's load_locustfile() will register it as a duplicate user class.
        globals()[FILES[user_name]].weight = int(user_name == TARGET_FILE)
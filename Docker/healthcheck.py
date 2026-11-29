#!/usr/bin/env python3
"""Container health check for Warracker.

Probes Gunicorn directly first (avoiding transient nginx "Connection refused"
logs during startup and supporting DISABLE_NGINX=true), then verifies Nginx
proxying when Nginx is enabled (see issues #190 and #239).

Uses Python's stdlib urllib so the runtime image does not need curl/libcurl.
"""
import os
import sys
import urllib.request


def _probe(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


def main() -> int:
    if not _probe("http://127.0.0.1:5000/api/health"):
        return 1
    if os.environ.get("DISABLE_NGINX", "false").lower() != "true":
        if not _probe("http://localhost/api/health"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

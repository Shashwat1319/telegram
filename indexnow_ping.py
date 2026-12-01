# -*- coding: utf-8 -*-
"""IndexNow ping — submit sitemap URLs to Bing/Yandex/Google(IndexNow) for fast crawl.

Usage:
  py indexnow_ping.py               # ping ALL sitemap URLs (first time / bulk)
  py indexnow_ping.py --changed URL # ping specific changed URL(s), repeatable

Key file must be at site root: netlify-redirector/<key>.txt (served at
https://smartgahr.netlify.app/<key>.txt — verified by IndexNow).
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SITE_DIR = ROOT / "netlify-redirector"
BASE_URL = "https://smartgahr.netlify.app"
API = "https://api.indexnow.org/indexnow"


def get_key() -> str:
    for f in SITE_DIR.glob("*.txt"):
        if f.name in ("robots.txt", "llms.txt"):
            continue
        content = f.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[0-9a-f]{32}", content):
            return content
    raise SystemExit("ERROR: IndexNow key file not found in netlify-redirector/")


def sitemap_urls() -> list:
    sm = (SITE_DIR / "sitemap.xml").read_text(encoding="utf-8")
    return re.findall(r"<loc>(.*?)</loc>", sm)


def ping(urls: list, key: str) -> None:
    payload = {
        "host": "smartgahr.netlify.app",
        "key": key,
        "keyLocation": f"{BASE_URL}/{key}.txt",
        "urlList": urls,
    }
    req = urllib.request.Request(
        API,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(f"IndexNow HTTP {resp.status} ({'OK' if resp.status == 200 else 'accepted'}) — {len(urls)} URLs submitted")


def main() -> None:
    key = get_key()
    if "--changed" in sys.argv:
        urls = [u for u in sys.argv[sys.argv.index("--changed") + 1:] if u.startswith("http")]
        if not urls:
            raise SystemExit("ERROR: --changed needs URL(s)")
    else:
        urls = sitemap_urls()
    ping(urls, key)


if __name__ == "__main__":
    main()

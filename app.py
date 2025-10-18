#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Labubu / POP MART stock alert worker.

Features:
- Text and/or CSS selector detection
- Exponential backoff on transient errors (429/5xx)
- Alert only on state change (OOS -> IN_STOCK) + cooldown
- Optional Telegram, Discord, Slack notifications
- Optional /health HTTP endpoint for uptime checks
- Light random jitter to avoid hammering patterns
- Content ETag/Last-Modified/hash tracking to log page changes
"""

import os, sys, time, random, threading, hashlib, logging, http.server, socketserver
from typing import Optional, Tuple
import requests
from bs4 import BeautifulSoup

# -------------------- Configuration via ENV --------------------
PRODUCT_URL          = os.environ.get("PRODUCT_URL", "").strip()
CHECK_INTERVAL_SEC   = int(os.environ.get("CHECK_INTERVAL_SEC", "60"))
MIN_INTERVAL_SEC     = max(20, int(os.environ.get("MIN_INTERVAL_SEC", "20")))  # safety floor
USER_AGENT           = os.environ.get("USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36")
TIMEOUT              = int(os.environ.get("HTTP_TIMEOUT", "20"))
CONNECT_TIMEOUT      = int(os.environ.get("CONNECT_TIMEOUT", "10"))
ADD_TO_CART_SELECTOR = os.environ.get("ADD_TO_CART_SELECTOR", "").strip()
IN_STOCK_TEXT        = os.environ.get("IN_STOCK_TEXT", "Add to Cart").strip()
OUT_OF_STOCK_TEXT    = os.environ.get("OUT_OF_STOCK_TEXT", "NOTIFY ME WHEN AVAILABLE").strip()
ALERT_COOLDOWN_SEC   = int(os.environ.get("ALERT_COOLDOWN_SEC", "600"))  # 10 min default

# Notifications
TELEGRAM_BOT_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID     = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DISCORD_WEBHOOK      = os.environ.get("DISCORD_WEBHOOK", "").strip()
SLACK_WEBHOOK        = os.environ.get("SLACK_WEBHOOK", "").strip()

# Health server
HEALTH_PORT          = os.environ.get("HEALTH_PORT", "").strip()  # set e.g. "8080" to enable

# Requests / retry
MAX_RETRIES          = int(os.environ.get("MAX_RETRIES", "4"))
BACKOFF_BASE         = float(os.environ.get("BACKOFF_BASE", "1.8"))
BACKOFF_CAP_SEC      = int(os.environ.get("BACKOFF_CAP_SEC", "120"))

# Logging
LOG_LEVEL            = os.environ.get("LOG_LEVEL", "INFO").upper()

# -------------------- Logging --------------------
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("labubu-stock")

# -------------------- Helpers --------------------
def _notify_all(msg: str):
    ok = False
    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            r = requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": msg}, timeout=10)
            if r.ok:
                ok = True
            else:
                log.warning("Telegram error %s: %s", r.status_code, r.text[:200])
        except Exception as e:
            log.warning("Telegram exception: %s", e)

    if DISCORD_WEBHOOK:
        try:
            r = requests.post(DISCORD_WEBHOOK, json={"content": msg}, timeout=10)
            if r.ok:
                ok = True
            else:
                log.warning("Discord error %s: %s", r.status_code, r.text[:200])
        except Exception as e:
            log.warning("Discord exception: %s", e)

    if SLACK_WEBHOOK:
        try:
            r = requests.post(SLACK_WEBHOOK, json={"text": msg}, timeout=10)
            if r.ok:
                ok = True
            else:
                log.warning("Slack error %s: %s", r.status_code, r.text[:200])
        except Exception as e:
            log.warning("Slack exception: %s", e)

    # Always print to logs as a fallback
    log.warning("[ALERT] %s", msg)
    return ok

def _fetch_html_with_retries(url: str) -> Tuple[str, Optional[str]]:
    """
    Returns (html, etag_or_hash).
    Uses ETag/Last-Modified when provided, otherwise content hash.
    Retries with exponential backoff on network / 429 / 5xx.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.8",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    backoff = BACKOFF_BASE
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = requests.get(url, headers=headers, timeout=(CONNECT_TIMEOUT, TIMEOUT))
            # Retry on transient statuses
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"Transient HTTP {r.status_code}", response=r)
            r.raise_for_status()
            html = r.text
            etag = r.headers.get("ETag") or r.headers.get("Last-Modified")
            if not etag:
                etag = hashlib.sha256(r.content).hexdigest()
            return html, etag
        except Exception as e:
            if attempt >= MAX_RETRIES:
                raise
            sleep_for = min(BACKOFF_CAP_SEC, backoff) + random.uniform(0, 1.5)
            log.warning("Fetch attempt %s/%s failed (%s). Backoff %.1fs", attempt, MAX_RETRIES, e, sleep_for)
            time.sleep(sleep_for)
            backoff *= BACKOFF_BASE
    return "", None

def _is_in_stock(html: str) -> bool:
    soup = BeautifulSoup(html, "html.parser")

    # CSS selector branch (if provided)
    if ADD_TO_CART_SELECTOR:
        btn = soup.select_one(ADD_TO_CART_SELECTOR)
        if btn:
            disabled = btn.has_attr("disabled") or ("disabled" in (btn.get("class") or []))
            txt = (btn.get_text(" ", strip=True) or "").lower()
            if "notify" in txt and "available" in txt:
                return False
            return not disabled

    # Text branch
    text = soup.get_text(" ", strip=True).lower()
    if OUT_OF_STOCK_TEXT and OUT_OF_STOCK_TEXT.lower() in text:
        return False
    if IN_STOCK_TEXT and IN_STOCK_TEXT.lower() in text:
        return True
    # fallback: look for generic 'add to cart' style words
    for kw in ("add to cart", "buy now", "checkout"):
        if kw in text:
            return True
    return False

# -------------------- Health server --------------------
class HealthHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK")
        else:
            self.send_response(404)
            self.end_headers()
    def log_message(self, fmt, *args):
        return  # silence default logging

def start_health_server(port: int):
    def _run():
        with socketserver.TCPServer(("", port), HealthHandler) as httpd:
            log.info("Health server listening on :%d", port)
            httpd.serve_forever()
    t = threading.Thread(target=_run, daemon=True)
    t.start()

# -------------------- Main loop --------------------
def main():
    if not PRODUCT_URL:
        log.error("Set PRODUCT_URL env var.")
        sys.exit(1)

    if HEALTH_PORT:
        try:
            start_health_server(int(HEALTH_PORT))
        except Exception as e:
            log.warning("Health server failed: %s", e)

    log.info("== Labubu Stock Alert Worker ==")
    log.info("PRODUCT_URL = %s", PRODUCT_URL)
    log.info("INTERVAL = %ss (min floor %ss)", CHECK_INTERVAL_SEC, MIN_INTERVAL_SEC)
    log.info("Telegram=%s, Discord=%s, Slack=%s",
             "on" if (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) else "off",
             "on" if DISCORD_WEBHOOK else "off",
             "on" if SLACK_WEBHOOK else "off")

    last_state: Optional[bool] = None
    last_alert_ts = 0.0
    last_etag = None

    base_interval = max(CHECK_INTERVAL_SEC, MIN_INTERVAL_SEC)

    while True:
        started = time.time()
        try:
            html, etag = _fetch_html_with_retries(PRODUCT_URL)
            if etag and etag != last_etag:
                log.info("[page-change] signature changed: %s -> %s", str(last_etag)[:12], str(etag)[:12])
                last_etag = etag

            in_stock = _is_in_stock(html)
            if last_state is None:
                log.info("[state] Initial in_stock=%s", in_stock)
            elif in_stock != last_state:
                log.info("[state] Changed: in_stock=%s", in_stock)

            now = time.time()
            if in_stock and (not last_state) and (now - last_alert_ts >= ALERT_COOLDOWN_SEC):
                _notify_all(f"🔥 LABUBU SAATAVILLA! {PRODUCT_URL}")
                last_alert_ts = now

            last_state = in_stock

        except Exception as e:
            log.warning("Fetch/parse error: %s", e)

        # sleep with small jitter (±10%)
        elapsed = time.time() - started
        wait = base_interval - elapsed
        wait = max(MIN_INTERVAL_SEC * 0.5, wait)  # ensure some floor
        jitter = random.uniform(-0.1, 0.1) * base_interval
        sleep_for = max(MIN_INTERVAL_SEC * 0.5, wait + jitter)
        time.sleep(sleep_for)

if __name__ == "__main__":
    main()

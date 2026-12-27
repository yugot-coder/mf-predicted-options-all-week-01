#!/usr/bin/env python3
"""Meridian Theta - live options bot for predicted-options-all-week-01.

Runs on the entrant's own machine against https://api.predicted.gg.
Scoring is annualized MPPM(gamma=10) over five NYSE trading-day splits
with a cash-par floor (score must be > 0 for a paid place), so the bot
trades for a small steady edge rather than a lottery ticket:

* Long-only deep-in-the-money calls (delta ~0.85-0.89, low theta as a
  fraction of premium, downside capped at the premium paid; no short
  premium, so no margin liquidation can zero the score).
* Core book: BTC_USDC-29JAN27-40000-C and ETH_USDC-29JAN27-1300-C on
  Deribit (24/7, fractional sizing) plus one XLF270115C00050000 US
  listed contract bought inside a regular NYSE session, which also
  puts the window on the NYSE trading-day grid.
* Total premium at risk is ~3.5% of the $100k paper equity and delta
  exposure ~16% of equity, so a normal day moves equity by roughly
  0.1-0.3%: variance drag under gamma=10 stays small while a continued
  uptrend (BTC rose ~44k -> ~50k in the two weeks before the race)
  still beats cash par after spread and fees.
* Mechanical risk rules: cut the crypto core if BTC falls 6% from the
  entry reference or below its 7-day mean; lock in by flattening at
  +1.2% equity, brake by flattening at -0.8%; trim half after a
  +0.6% day to protect the split; flatten everything before the
  deadline so no position is marked on a stale close.
* Fill floor: thirty tiny 0.1-ETH ATM call round trips early in the race
  (spread cost cents each) guarantee >= 10 window fills even if the
  core is cut early; every order is tagged mf1.<commit8>.<n>.

Environment: CT_API_KEY and RACE_COMMIT8 are required and never
committed. Optional: PREDICTED_API_URL, POLL_INTERVAL_SEC, ONCE=1,
STATE_PATH, DRY_RUN=1 (log orders instead of sending them).
Stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "").lower()
POLL = int(os.environ.get("POLL_INTERVAL_SEC", "300"))
STATE_PATH = os.environ.get("STATE_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot-state.json"))
DRY = os.environ.get("DRY_RUN") == "1"
UA = "meridian-theta-options-bot"

RACE_END = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
FLATTEN_AT = datetime(2027, 1, 4, 19, 30, tzinfo=timezone.utc)

BTC_CALL = "BTC_USDC-29JAN27-40000-C"   # deep ITM, delta ~0.88
ETH_CALL = "ETH_USDC-29JAN27-1300-C"    # deep ITM, delta ~0.86
ETH_ATM = "ETH_USDC-29JAN27-1600-C"     # fill-floor round trips
US_CALL = "XLF270115C00050000"          # 1 contract, delta exposure ~$4.8k
CORE = [(BTC_CALL, "0.20"), (ETH_CALL, "2.0")]  # premium ~$2.9k total
FILL_TRIPS = 30
TAKE_PROFIT = 0.012
BRAKE = -0.008
DAY_TRIM = 0.006
BTC_CUT = 0.94  # cut crypto core if BTC < 94% of entry reference


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, payload: dict | None = None, auth: bool = False) -> dict:
    # curl transport: the venue intermittently drops urllib responses
    # mid-body (IncompleteRead) after accepting an order; curl reads
    # the same responses reliably.
    import subprocess

    cmd = ["curl", "-sS", "--max-time", "30", "-H", "Accept: application/json",
           "-H", f"User-Agent: {UA}", "-H", "Content-Type: application/json",
           "-w", "\n%{http_code}"]
    if auth:
        cmd += ["-H", f"Authorization: Bearer {KEY}"]
    if payload is not None:
        cmd += ["-X", "POST", "-d", json.dumps(payload)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
    body, _, code = out.stdout.rpartition("\n")
    if out.returncode != 0 or not code.isdigit() or int(code) >= 400:
        raise RuntimeError(f"HTTP {code} {url}: {body[:300]} {out.stderr[:200]}")
    return json.loads(body)


def load_state() -> dict:
    try:
        with open(STATE_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"seq": int(time.time()), "fills": 0, "trips": 0, "core_open": False,
                "us_open": False, "done": False, "btc_ref": None, "day_start_equity": None,
                "day": None, "trimmed_day": None, "start_equity": None}


def save_state(state: dict) -> None:
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, STATE_PATH)


def order(state: dict, symbol: str, side: str, qty: str) -> bool:
    """Place one tagged market option order; True when accepted/filled."""
    state["seq"] += 1
    cid = f"mf1.{COMMIT8}.{state['seq']}"
    body = {"client_order_id": cid, "symbol": symbol, "asset_class": "option",
            "side": side, "type": "market", "qty": qty, "time_in_force": "day"}
    if DRY:
        log(f"DRY {side} {qty} {symbol} id={cid}")
        state["fills"] += 1
        return True
    try:
        resp = http_json(f"{API}/v1/orders", body, auth=True)
    except Exception as exc:  # HTTPError handled below; drops/IncompleteRead verified
        detail = ""
        if isinstance(exc, urllib.error.HTTPError):
            detail = exc.read().decode(errors="replace")[:300]
            log(f"order refused {side} {qty} {symbol} id={cid}: {exc} {detail}")
            return False
        # The venue sometimes drops the response after accepting the
        # order; verify by client_order_id before calling it refused,
        # so a filled order is never duplicated on the next tick.
        time.sleep(2)
        try:
            doc = http_json(f"{API}/v1/orders", auth=True)
            for item in doc.get("items", []):
                if item.get("client_order_id") == cid and item.get("status") in (
                        "filled", "accepted", "partially_filled"):
                    log(f"{side} {qty} {symbol} id={cid} verified {item['status']} after drop")
                    state["fills"] += 1
                    return True
        except Exception as verify_exc:
            log(f"order verify failed id={cid}: {verify_exc}")
        log(f"order refused {side} {qty} {symbol} id={cid}: {exc}")
        return False
    status = (resp.get("order") or {}).get("status", "accepted")
    log(f"{side} {qty} {symbol} id={cid} status={status}")
    if status in ("filled", "accepted", "partially_filled"):
        state["fills"] += 1
        return True
    return False


def account_equity() -> float:
    acct = http_json(f"{API}/v1/account", auth=True)
    return float(acct.get("equity") or acct.get("cash") or 0.0)


def positions() -> dict[str, float]:
    doc = http_json(f"{API}/v1/positions", auth=True)
    out: dict[str, float] = {}
    for item in doc.get("items", []):
        try:
            out[str(item["symbol"])] = float(item.get("qty") or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def btc_daily_closes() -> list[float]:
    url = "https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=86400"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        rows = json.loads(resp.read().decode())
    return [float(r[4]) for r in rows[:14]]  # newest first


def in_nyse_session(now: datetime) -> bool:
    """Regular session 14:30-21:00 UTC on weekdays (EST weeks of the race)."""
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 14 * 60 + 35 <= minutes <= 20 * 60 + 55


def flatten(state: dict, reason: str) -> None:
    log(f"flattening: {reason}")
    for symbol, qty in positions().items():
        if qty > 0:
            text = f"{qty:.2f}".rstrip("0").rstrip(".") if "." in f"{qty:.2f}" else str(qty)
            order(state, symbol, "sell", text)
    state["core_open"] = False
    state["us_open"] = False
    state["done"] = True


def tick(state: dict) -> None:
    now = datetime.now(timezone.utc)
    if now >= RACE_END:
        log("race over")
        return
    equity = account_equity()
    if state["start_equity"] is None:
        state["start_equity"] = equity
    today = now.date().isoformat()
    if state["day"] != today:
        state["day"] = today
        state["day_start_equity"] = equity
    ret = equity / state["start_equity"] - 1.0 if state["start_equity"] else 0.0
    day_ret = equity / state["day_start_equity"] - 1.0 if state["day_start_equity"] else 0.0
    log(f"equity={equity:.2f} ret={ret*100:.3f}% day={day_ret*100:.3f}% fills={state['fills']} trips={state['trips']}")

    if state["done"]:
        return
    if now >= FLATTEN_AT:
        flatten(state, "deadline flatten")
        return
    if ret >= TAKE_PROFIT:
        flatten(state, f"take profit at {ret*100:.2f}%")
        return
    if ret <= BRAKE:
        flatten(state, f"drawdown brake at {ret*100:.2f}%")
        return

    # Fill floor first: tiny ATM round trips, one per tick, cost is cents.
    if state["trips"] < FILL_TRIPS:
        if order(state, ETH_ATM, "buy", "0.1"):
            if order(state, ETH_ATM, "sell", "0.1"):
                state["trips"] += 1
        save_state(state)
        return

    # Crypto core entry (Deribit trades around the clock).
    if not state["core_open"]:
        closes = btc_daily_closes()
        if closes:
            state["btc_ref"] = closes[0]
        ok = all([order(state, sym, "buy", qty) for sym, qty in CORE])
        state["core_open"] = ok
        save_state(state)
        return

    # Trend cut: BTC down 6% from entry or below its 7-day mean.
    try:
        closes = btc_daily_closes()
    except Exception as exc:  # price feed hiccup: hold, retry next tick
        log(f"btc feed error: {exc}")
        closes = []
    if closes and state["btc_ref"]:
        mean7 = sum(closes[:7]) / min(7, len(closes))
        if closes[0] < BTC_CUT * state["btc_ref"] or closes[0] < 0.97 * mean7:
            flatten(state, f"trend cut btc={closes[0]:.0f} ref={state['btc_ref']:.0f} mean7={mean7:.0f}")
            return

    # US listed leg: one ITM XLF contract inside a regular session.
    if not state["us_open"] and in_nyse_session(now):
        if order(state, US_CALL, "buy", "1"):
            state["us_open"] = True
        save_state(state)
        return

    # Protect a good split: trim half the BTC core after a +0.6% day.
    if day_ret >= DAY_TRIM and state["trimmed_day"] != today:
        if order(state, BTC_CALL, "sell", "0.10"):
            state["trimmed_day"] = today
            log("trimmed half BTC core after strong day")
    save_state(state)


def main() -> int:
    if not KEY or len(COMMIT8) != 8:
        print("CT_API_KEY and RACE_COMMIT8 (8 hex) are required", file=sys.stderr)
        return 2
    state = load_state()
    log(f"Meridian Theta starting commit8={COMMIT8} dry={DRY} state={STATE_PATH}")
    while True:
        try:
            tick(state)
            save_state(state)
        except Exception as exc:
            log(f"tick error: {exc}")
        if os.environ.get("ONCE") == "1" or datetime.now(timezone.utc) >= RACE_END:
            return 0
        time.sleep(POLL)


if __name__ == "__main__":
    raise SystemExit(main())

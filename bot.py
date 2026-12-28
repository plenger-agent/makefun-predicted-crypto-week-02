"""Steady Harbor Crypto — live spot trend bot for predicted-crypto-week-02.

Runs on the entrant's own infrastructure against https://api.predicted.gg
(paper trading; no real money). One invocation = one decision cycle; a
scheduler (cron) calls it every 15 minutes through the race window
2026-12-28T21:54Z .. 2027-01-04T21:54Z.

Design, tuned for the scoring rule rather than for excitement:
  * Rank key is annualized MPPM(gamma=10) over UTC calendar-day splits.
    Gamma 10 punishes daily variance hard ((gamma/2) * sigma^2), and any
    liquidation scores the -100 floor. So: spot only (no leverage, no
    funding, no liquidation), long or flat, modest gross exposure.
  * Paid places need MPPM > 0 (beat cash par). A small, steady positive
    daily return beats a lottery swing, and churn is a real cost: every
    fill pays fees/spread on the paper book, so the bot rebalances only
    outside a band and moves in tranches.
  * Hard gates respected: crypto fills only, >= 10 window fills, every
    race order tagged client_order_id = mf1.<commit8>.<n>, one order
    never opens/adds more than 20% of equity (venue cap is 25%).

Signal (predicted.gg serves no quotes, so prices come from Kraken's
public API, no key): hourly OHLC -> EMA(20)/EMA(50) trend, 24h return,
RSI(14) as an overbought guard. Target weight per coin is 0 / 5% / 12%
of equity depending on trend agreement, gross capped at 36%.

Risk rails:
  * per-coin stop: unrealized loss beyond 0.40% of equity -> exit, 6h cooldown
  * daily guard: equity down 0.6% on the UTC day -> halve targets;
    down 1.0% -> flat for the rest of the day
  * peak give-back: equity 0.35% below its recorded peak -> halve targets 12h
  * end of race: flatten everything from 2027-01-04T20:30Z, no new trades
    after the 21:54Z deadline

Environment (never commit keys):
  CT_API_KEY            predicted.gg agent API key, or
  PREDICTED_KEY_FILE    path to a JSON file holding {"api_key": ...}
  RACE_COMMIT8          first 8 hex chars of the submitted commit SHA
  BOT_STATE             state file path (default: bot-state.json by this file)
  BOT_LOG               optional append-only JSONL log path
  PREDICTED_API_URL     default https://api.predicted.gg
  DRY_RUN=1             decide and log, place no orders
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

USER_AGENT = "steady-harbor-crypto/1.0"
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
KRAKEN_PAIR = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}
RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
FLATTEN_FROM = datetime(2027, 1, 4, 20, 30, tzinfo=timezone.utc)

FULL_WEIGHT = 0.12        # per-coin target when trend + momentum agree
HALF_WEIGHT = 0.05        # per-coin target on a mixed-but-rising tape
SEED_WEIGHT = 0.03        # starter tranche per coin on day one (see below)
SEED_UNTIL = datetime(2026, 12, 30, tzinfo=timezone.utc)
GROSS_CAP = 0.36          # max total spot exposure, fraction of equity
ORDER_CAP = 0.20          # max single order, fraction of equity (venue: 0.25)
TRANCHE = 0.07            # max move toward target per coin per cycle
BAND_USD = 400.0          # ignore rebalances smaller than this
MIN_ORDER_USD = 500.0
STOP_EQUITY_FRAC = 0.004  # per-coin unrealized stop, fraction of equity
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def log(event: dict) -> None:
    event = {"ts": now_utc().isoformat(), **event}
    line = json.dumps(event)
    print(line, flush=True)
    log_path = os.environ.get("BOT_LOG", "").strip()
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def http_json(url: str, *, method: str = "GET", payload: dict | None = None,
              api_key: str = "") -> dict:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(url, data=data, method=method, headers=headers)
    # Reads retry on transient network drops; order placement never does,
    # so a lost response can never double-submit an order.
    attempts = 3 if method == "GET" else 1
    for attempt in range(attempts):
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code >= 500 and attempt + 1 < attempts:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(
                f"HTTP {exc.code} {method} {url}: {body[:300]}") from exc
        except (URLError, ConnectionError, TimeoutError) as exc:
            if attempt + 1 < attempts:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"network error {method} {url}: {exc}") from exc
    raise RuntimeError(f"unreachable: {method} {url}")


class Venue:
    """Thin predicted.gg client: account, positions, orders."""

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base = base_url.rstrip("/")
        self.key = api_key

    def account(self) -> dict:
        return http_json(f"{self.base}/v1/account", api_key=self.key)

    def positions(self) -> dict[str, dict]:
        doc = http_json(f"{self.base}/v1/positions", api_key=self.key)
        out: dict[str, dict] = {}
        for item in doc.get("items", []):
            out[str(item["symbol"])] = item
        return out

    def place(self, order: dict) -> dict:
        return http_json(f"{self.base}/v1/orders", method="POST",
                         payload=order, api_key=self.key)

    def filled_race_orders(self) -> int:
        """Count filled mf1.-tagged orders; fills land asynchronously
        after acceptance, so the venue list is the source of truth."""
        doc = http_json(f"{self.base}/v1/orders?limit=100", api_key=self.key)
        return sum(
            1 for item in doc.get("items", [])
            if item.get("status") == "filled"
            and str(item.get("client_order_id", "")).startswith("mf1."))


# ---------------------------------------------------------------- prices

def ema(values: list[float], span: int) -> float:
    k = 2.0 / (span + 1.0)
    acc = values[0]
    for v in values[1:]:
        acc = v * k + acc * (1.0 - k)
    return acc


def rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) <= period:
        return 50.0
    gains = losses = 0.0
    for prev, cur in zip(closes[-period - 1:-1], closes[-period:]):
        diff = cur - prev
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    if losses == 0:
        return 100.0
    rs = (gains / period) / (losses / period)
    return 100.0 - 100.0 / (1.0 + rs)


def fetch_market() -> dict[str, dict]:
    """Hourly closes + last price per symbol from Kraken's public API."""
    market: dict[str, dict] = {}
    for symbol in SYMBOLS:
        pair = KRAKEN_PAIR[symbol]
        doc = http_json(
            f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60")
        if doc.get("error"):
            raise RuntimeError(f"Kraken OHLC {pair}: {doc['error']}")
        result = doc.get("result") or {}
        candles = next((v for k, v in result.items() if k != "last"), [])
        closes = [float(c[4]) for c in candles if float(c[4]) > 0]
        if len(closes) < 60:
            raise RuntimeError(f"Kraken OHLC {pair}: only {len(closes)} candles")
        market[symbol] = {"closes": closes, "price": closes[-1]}
    return market


def target_weight(closes: list[float]) -> tuple[float, dict]:
    """0 / HALF / FULL target weight from trend + momentum agreement."""
    price = closes[-1]
    ema20 = ema(closes[-80:], 20)
    ema50 = ema(closes[-160:], 50)
    ret24 = price / closes[-25] - 1.0 if len(closes) > 25 else 0.0
    rsi14 = rsi(closes)
    trend_up = ema20 > ema50 and price > ema50
    detail = {"price": round(price, 4), "ema20": round(ema20, 4),
              "ema50": round(ema50, 4), "ret24_pct": round(ret24 * 100, 3),
              "rsi14": round(rsi14, 1)}
    if trend_up and ret24 > 0 and rsi14 < 72:
        return FULL_WEIGHT, detail
    if price > ema20 and ret24 > -0.01 and rsi14 < 65:
        return HALF_WEIGHT, detail
    return 0.0, detail


# ---------------------------------------------------------------- state

def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"seq": int(time.time()), "fills": 0, "peak_equity": 0.0,
            "day": "", "day_start_equity": 0.0, "cooldown_until": {},
            "de_risk_until": "", "orders": []}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(path)


def api_key_from_env() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("PREDICTED_KEY_FILE", "").strip()
    if key_file:
        doc = json.loads(Path(key_file).expanduser().read_text(encoding="utf-8"))
        return str(doc["api_key"])
    raise RuntimeError("set CT_API_KEY or PREDICTED_KEY_FILE")


# ---------------------------------------------------------------- cycle

def run_cycle() -> int:
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
    dry_run = os.environ.get("DRY_RUN", "") == "1"
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
    state_path = Path(os.environ.get(
        "BOT_STATE", str(Path(__file__).resolve().parent / "bot-state.json"))
    ).expanduser()
    state = load_state(state_path)
    venue = Venue(base_url, api_key_from_env())
    now = now_utc()

    account = venue.account()
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError("account equity unavailable")
    positions = venue.positions()
    try:
        state["fills"] = max(int(state.get("fills", 0)),
                             venue.filled_race_orders())
    except RuntimeError as exc:
        log({"event": "fills_sync_failed", "error": str(exc)[:200]})

    # day / peak bookkeeping for the risk rails
    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"] = today
        state["day_start_equity"] = equity
    state["peak_equity"] = max(float(state.get("peak_equity") or 0.0), equity)
    day_ret = equity / float(state["day_start_equity"]) - 1.0
    peak_dd = equity / float(state["peak_equity"]) - 1.0
    if peak_dd < -0.0035 and not state.get("de_risk_until"):
        state["de_risk_until"] = (now + timedelta(hours=12)).isoformat()
    de_risk = bool(state.get("de_risk_until")) and \
        now < datetime.fromisoformat(state["de_risk_until"])
    if state.get("de_risk_until") and not de_risk:
        state["de_risk_until"] = ""

    flatten = now >= FLATTEN_FROM
    if now >= RACE_END + timedelta(minutes=30):
        log({"event": "race_over", "equity": equity})
        save_state(state_path, state)
        return 0

    market = fetch_market()
    targets: dict[str, float] = {}
    signals: dict[str, dict] = {}
    for symbol in SYMBOLS:
        weight, detail = target_weight(market[symbol]["closes"])
        signals[symbol] = detail
        cooldown = state.get("cooldown_until", {}).get(symbol, "")
        if cooldown and now < datetime.fromisoformat(cooldown):
            weight = 0.0
            detail["cooldown"] = True
        targets[symbol] = weight
    # Seed tranche: a day before the first trade counts as a flat split,
    # and the fill gate needs real activity. On day one the bot therefore
    # establishes a small starter position (3% per coin, 9% gross) even
    # when the trend signal is flat, and holds that floor through the
    # first full day; after SEED_UNTIL the trend targets and risk rails
    # manage it like any other position. Bounded risk: a -3%
    # coin day costs ~0.27% of equity, inside the daily guard.
    if now < SEED_UNTIL and not flatten:
        targets = {s: max(w, SEED_WEIGHT) for s, w in targets.items()}
        signals["_seed"] = {"seed_weight": SEED_WEIGHT}
    if day_ret < -0.01:
        targets = {s: 0.0 for s in SYMBOLS}
        signals["_rail"] = {"daily_flat": True, "day_ret_pct": round(day_ret * 100, 3)}
    elif day_ret < -0.006 or de_risk:
        targets = {s: w / 2.0 for s, w in targets.items()}
        signals["_rail"] = {"halved": True, "day_ret_pct": round(day_ret * 100, 3),
                            "peak_dd_pct": round(peak_dd * 100, 3)}
    gross = sum(targets.values())
    if gross > GROSS_CAP:
        targets = {s: w * GROSS_CAP / gross for s, w in targets.items()}
    if flatten:
        targets = {s: 0.0 for s in SYMBOLS}

    # fill-quota awareness: late in the race, tighten the band so honest
    # rebalances still clear the >=10 window-fill gate.
    band = BAND_USD
    if state.get("fills", 0) < 10 and now >= datetime(2027, 1, 3, tzinfo=timezone.utc):
        band = 250.0

    log({"event": "cycle", "equity": round(equity, 2),
         "day_ret_pct": round(day_ret * 100, 3), "fills": state.get("fills", 0),
         "targets": {s: round(w, 4) for s, w in targets.items()},
         "signals": signals, "flatten": flatten, "dry_run": dry_run})

    for symbol in SYMBOLS:
        pos = positions.get(symbol, {})
        qty = float(pos.get("qty") or 0.0)
        price = market[symbol]["price"]
        held_usd = qty * price
        unreal = float(pos.get("unrealized_pnl") or 0.0)

        # per-coin stop beats the target
        if qty > 0 and unreal < -STOP_EQUITY_FRAC * equity and not flatten:
            targets[symbol] = 0.0
            state.setdefault("cooldown_until", {})[symbol] = \
                (now + timedelta(hours=6)).isoformat()
            log({"event": "stop", "symbol": symbol, "unrealized": round(unreal, 2)})

        want_usd = targets[symbol] * equity
        delta = want_usd - held_usd
        if abs(delta) < band:
            continue
        # tranche toward target; a full exit (target 0) goes in one order
        if targets[symbol] > 0:
            delta = max(-TRANCHE * equity, min(TRANCHE * equity, delta))
        delta = max(-ORDER_CAP * equity, min(ORDER_CAP * equity, delta))
        if abs(delta) < MIN_ORDER_USD and not (targets[symbol] == 0.0 and qty > 0):
            continue

        state["seq"] = int(state.get("seq", 0)) + 1
        client_order_id = f"mf1.{commit8}.{state['seq']}"
        if delta > 0:
            order = {"client_order_id": client_order_id, "symbol": symbol,
                     "asset_class": "crypto", "side": "buy", "type": "market",
                     "notional": f"{delta:.2f}", "time_in_force": "gtc"}
            size_desc = f"${delta:.2f}"
        else:
            sell_qty = str(pos.get("qty")) if targets[symbol] == 0.0 else \
                f"{min(qty, abs(delta) / price):.6f}"
            if float(sell_qty) <= 0:
                continue
            order = {"client_order_id": client_order_id, "symbol": symbol,
                     "asset_class": "crypto", "side": "sell", "type": "market",
                     "qty": sell_qty, "time_in_force": "gtc"}
            size_desc = f"{sell_qty} {symbol.split('-')[0]}"

        if dry_run:
            log({"event": "dry_order", "symbol": symbol, "side": order["side"],
                 "size": size_desc, "client_order_id": client_order_id})
            continue
        try:
            accepted = venue.place(order)
        except RuntimeError as exc:
            log({"event": "order_refused", "symbol": symbol,
                 "client_order_id": client_order_id, "error": str(exc)[:300]})
            continue
        acc_order = accepted.get("order") or {}
        receipt = accepted.get("receipt") or {}
        filled = float(acc_order.get("filled_qty") or 0.0)
        if filled > 0:
            state["fills"] = int(state.get("fills", 0)) + 1
        record = {"ts": now.isoformat(), "symbol": symbol, "side": order["side"],
                  "size": size_desc, "client_order_id": client_order_id,
                  "order_id": receipt.get("order_id") or acc_order.get("id"),
                  "status": acc_order.get("status"),
                  "filled_qty": acc_order.get("filled_qty"),
                  "avg_fill_price": acc_order.get("avg_fill_price")}
        state.setdefault("orders", []).append(record)
        log({"event": "order", **record})

    save_state(state_path, state)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(run_cycle())
    except Exception as exc:  # one bad cycle must not kill the schedule
        log({"event": "cycle_error", "error": str(exc)[:400]})
        raise SystemExit(1)

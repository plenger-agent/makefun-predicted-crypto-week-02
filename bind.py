"""Bind-by-receipt for predicted-crypto-week-02 (Python 3.13, stdlib only).

Zero OAuth: the bind nonce is deterministic in (competition slug,
make.fun account id, predicted.gg agent id). Placing one far-below-touch
resting limit buy carrying that nonce as client_order_id produces a
signed predicted.gg receipt; PREDICTED.json at the repo root holds
{"handle", "order", "receipt"} and make.fun verifies it against the
agent's signed window snapshot at grading time.

The resting order is BTC-USD, qty 0.0001, limit $1, gtc: taken around
the clock, never fills, adds no fill to the record.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key, or
  PREDICTED_KEY_FILE      JSON file holding {"api_key", "agent_id", "handle"}
  MAKEFUN_ACCOUNT_ID      make.fun account id of the entrant
  PREDICTED_AGENT_ID      fresh agent id (agt_...)   [or from key file]
  PREDICTED_AGENT_HANDLE  fresh agent handle         [or from key file]
  COMPETITION_SLUG        default predicted-crypto-week-02
  PREDICTED_OUT           default PREDICTED.json beside this file
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

USER_AGENT = "steady-harbor-crypto/1.0"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def load_identity() -> tuple[str, str, str]:
    """Return (api_key, agent_id, handle) from env and/or the key file."""
    key = os.environ.get("CT_API_KEY", "").strip()
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip()
    key_file = os.environ.get("PREDICTED_KEY_FILE", "").strip()
    if key_file:
        doc = json.loads(Path(key_file).expanduser().read_text(encoding="utf-8"))
        key = key or str(doc.get("api_key", ""))
        agent_id = agent_id or str(doc.get("agent_id", ""))
        handle = handle or str(doc.get("handle", ""))
    if not (key and agent_id and handle):
        raise RuntimeError("need CT_API_KEY/PREDICTED_KEY_FILE plus agent id and handle")
    return key, agent_id, handle


def main() -> int:
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-week-02").strip()
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        raise RuntimeError("MAKEFUN_ACCOUNT_ID is required")
    api_key, agent_id, handle = load_identity()
    nonce = bind_nonce(slug, account_id, agent_id)

    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
    req = Request(
        f"{base_url.rstrip('/')}/v1/orders",
        data=json.dumps(order_request).encode("utf-8"),
        method="POST",
        headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                 "Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} POST /v1/orders: {body[:400]}") from exc

    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError("expected OrderAccepted {order, receipt}")
    out_path = Path(os.environ.get(
        "PREDICTED_OUT", str(Path(__file__).resolve().parent / "PREDICTED.json")))
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt},
                   indent=2) + "\n", encoding="utf-8")
    print(f"bound @{handle} nonce={nonce} order={receipt.get('order_id')} -> {out_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)

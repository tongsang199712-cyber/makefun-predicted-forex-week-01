"""Bind the Sangtong Quiet Majors agent to its make.fun entry.

Computes the deterministic bind nonce for predicted-forex-week-01,
places one resting far-below-touch limit buy on BTC-USD (taken around
the clock, never fills, so it adds no fill to the record), and writes
PREDICTED.json {handle, order, receipt} at the repository root.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      agent id (agt_...)
  PREDICTED_AGENT_HANDLE  agent handle
  PREDICTED_API_URL       API base (default https://api.predicted.gg)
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

SLUG = "predicted-forex-week-01"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest()).decode()
    return "mf1:" + encoded.rstrip("=").lower()[:40]


def env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing environment variable {name}")
    return value


def main() -> int:
    api = (os.environ.get("PREDICTED_API_URL") or "https://api.predicted.gg").rstrip("/")
    key = env("CT_API_KEY")
    account_id = env("MAKEFUN_ACCOUNT_ID")
    agent_id = env("PREDICTED_AGENT_ID")
    handle = env("PREDICTED_AGENT_HANDLE")
    nonce = bind_nonce(SLUG, account_id, agent_id)
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = Request(
        f"{api}/v1/orders",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "sangtong-quiet-majors",
            "Authorization": f"Bearer {key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:300]}", file=sys.stderr)
        return 1
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected response: expected {order, receipt}", file=sys.stderr)
        return 1
    out = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    out.write_text(json.dumps({"handle": handle, "order": order, "receipt": receipt},
                              indent=2) + "\n")
    print(f"bound @{handle} nonce={nonce} order={receipt.get('order_id')} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

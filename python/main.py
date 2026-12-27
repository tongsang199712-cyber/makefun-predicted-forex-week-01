"""Sangtong Quiet Majors: a small-size major-pair forex bot for predicted.gg.

Built for the make.fun `predicted-forex-week-01` race (asset_class "fx",
five forex trading days, MPPM gamma=10). The scoring punishes variance
hard and puts any liquidation on the floor, so this bot trades like it
is being paid for calm, not for heroics:

- Universe: the six USD major pairs on MASSIVE_FX (EUR-USD, GBP-USD,
  AUD-USD, USD-CAD, USD-CHF, USD-JPY), intersected every hour with
  GET /v1/instruments?asset_class=fx. No crosses, no USD-MXN (10%
  margin), nothing outside the fx class, ever.
- Signal: 20-minute vs 90-minute EMA of Kraken's public spot mid for
  the same pair, seeded from Kraken 1-minute OHLC at startup so the
  first decision is informed, then updated once a minute. predicted.gg
  serves no quotes, so the reference price comes from Kraken; orders
  themselves are market orders on predicted.gg.
- Size: target notional per pair is at most 5% of equity, scaled by
  trend strength; gross exposure is capped at 18% of equity. With 5%
  margin on majors, margin in use stays under 1% of equity, so
  liquidation would need a move that does not happen in majors.
  Each single order is capped at 2.5% of equity, so a position is
  built in staged slices over consecutive cycles instead of one clip.
- Rails: a pair whose price moves 0.7% against its entry reference is
  flattened and cooled down for three hours; a day that loses 0.6% of
  equity is flattened and halted until the next trading day.
- Clock: no orders in the 4:55-5:15 pm New York rollover pause, none
  while the market is closed (weekends and the Dec 31 5 pm to Jan 3
  5 pm New Year closure), positions halved before each 5 pm cut to
  cut overnight financing and gap risk, flattened outright before the
  New Year closure, and no new orders after 4:20 pm on the final day
  (Jan 4) so the scored mark is not spent on spread.
- Tagging: every race order carries client_order_id
  "mf1.<commit8>.<n>" with a persistent counter that is written to
  disk before the order is sent, so a crash can never reuse a tag.

Environment (never commit keys):
  CT_API_KEY      predicted.gg agent API key (required)
  RACE_COMMIT8    first 8 hex chars of the submitted commit (required)
  PREDICTED_API_URL / CT_API_URL   API base (default https://api.predicted.gg)
  DRY_RUN=1       print intended orders, send nothing
  ONCE=1          run one cycle and exit
  POLL_SEC        seconds between cycles (default 60)
  STATE_PATH      state file (default ~/.local/state/sangtong-quiet-majors/state.json)
"""

from __future__ import annotations

import gzip
import http.client
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

API_DEFAULT = "https://api.predicted.gg"
USER_AGENT = "sangtong-quiet-majors"
NY = ZoneInfo("America/New_York")
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")

# Preferred universe, in priority order. Only pairs the fx instrument
# list currently offers (and does not mark close-only) are traded.
PREFERRED = [
    "EUR-USD.MASSIVE_FX",
    "GBP-USD.MASSIVE_FX",
    "AUD-USD.MASSIVE_FX",
    "USD-CAD.MASSIVE_FX",
    "USD-CHF.MASSIVE_FX",
    "USD-JPY.MASSIVE_FX",
]

EMA_FAST_MIN = 20
EMA_SLOW_MIN = 90
DEADBAND = 0.00025          # 2.5 bp EMA gap before a trend counts
FULL_STRENGTH_GAP = 0.0015  # 15 bp gap = full size
MAX_PAIR_FRAC = 0.05        # per-pair target notional cap, fraction of equity
MAX_GROSS_FRAC = 0.18       # whole-book gross cap
MAX_ORDER_FRAC = 0.025      # one order at most 2.5% of equity (staged entry)
REBALANCE_FRAC = 0.008      # ignore drift smaller than 0.8% of equity
PAIR_STOP = 0.007           # flatten a pair 0.7% against its entry reference
DAY_STOP = 0.006            # flatten and halt a day down 0.6%
COOLDOWN_SEC = 3 * 3600
RACE_END_UTC = datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc)
HOLIDAY_CLOSE_NY = datetime(2026, 12, 31, 17, 0, tzinfo=NY)
HOLIDAY_OPEN_NY = datetime(2027, 1, 3, 17, 0, tzinfo=NY)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


# ---------------------------------------------------------------- HTTP

def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              timeout: int = 25, retries: int = 0) -> dict:
    """JSON over HTTPS. GETs may retry transport failures; POSTs never do,
    because a blind retry of an order could double it."""
    data = None if payload is None else json.dumps(payload).encode()
    # Accept-Encoding gzip matters: predicted.gg's chunked identity
    # responses truncate mid-body often enough to matter (the 14-item
    # instruments list especially); gzipped ones arrive whole.
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT,
               "Content-Type": "application/json", "Accept-Encoding": "gzip"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urlopen(Request(url, data=data, headers=headers,
                                 method="GET" if payload is None else "POST"),
                         timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode())
        except HTTPError as exc:
            body = exc.read().decode(errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {url.split('?')[0]}: {body[:300]}") from exc
        except (http.client.IncompleteRead, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"transport failure {url.split('?')[0]}: {last_exc}")


# ---------------------------------------------------------------- clock

def ny_now(now_utc: datetime | None = None) -> datetime:
    return (now_utc or datetime.now(timezone.utc)).astimezone(NY)


def market_open(now_utc: datetime | None = None) -> tuple[bool, str]:
    """Forex hours: Sun 5 pm to Fri 5 pm New York, daily 4:55-5:15 pm
    rollover pause, plus the New Year closure. Returns (open, reason)."""
    now = ny_now(now_utc)
    if HOLIDAY_CLOSE_NY <= now < HOLIDAY_OPEN_NY:
        return False, "new-year closure"
    minutes = now.hour * 60 + now.minute
    if 16 * 60 + 55 <= minutes < 17 * 60 + 15:
        return False, "rollover pause"
    wd = now.weekday()  # Mon=0 .. Sun=6
    if wd == 5:
        return False, "saturday"
    if wd == 6 and minutes < 17 * 60 + 15:
        return False, "sunday before open"
    if wd == 4 and minutes >= 16 * 60 + 55:
        return False, "friday after close"
    return True, "open"


def trading_day_key(now_utc: datetime | None = None) -> str:
    """The forex trading day ends 5 pm New York; after that the next
    day has already begun."""
    now = ny_now(now_utc)
    day = now.date() + timedelta(days=1) if now.hour >= 17 else now.date()
    return day.isoformat()


def overnight_phase(now_utc: datetime | None = None) -> str:
    """'trim' in the 4:20-4:55 pm window before the daily cut,
    'holiday_flatten' on Dec 31 afternoon, 'final_hold' on Jan 4
    afternoon, else 'normal'."""
    now = ny_now(now_utc)
    minutes = now.hour * 60 + now.minute
    if now.date().isoformat() == "2026-12-31" and minutes >= 15 * 60 + 30:
        return "holiday_flatten"
    if now.date().isoformat() == "2027-01-04" and minutes >= 16 * 60 + 20:
        return "final_hold"
    if 16 * 60 + 20 <= minutes < 16 * 60 + 55:
        return "trim"
    return "normal"


# ---------------------------------------------------------------- sizing

def unit_value_usd(symbol: str, price: float) -> float:
    """USD value of one unit of base currency. USD-quoted pairs are
    worth their price; USD-base pairs are worth one dollar."""
    base, _, quote_ccy = symbol.split(".")[0].partition("-")
    if quote_ccy == "USD":
        return price
    if base == "USD":
        return 1.0
    raise ValueError(f"{symbol} has no USD side")


def floor_to_increment(qty: float, increment: float) -> float:
    if increment <= 0:
        return qty
    return math.floor(qty / increment + 1e-9) * increment


def format_qty(qty: float, increment: float) -> str:
    """Decimal string for qty, with no more places than the increment
    itself carries (MASSIVE_FX steps are whole units)."""
    text = f"{increment:.10f}".rstrip("0")
    decimals = len(text.split(".")[1]) if "." in text else 0
    return f"{qty:.{decimals}f}"


def target_fraction(gap: float, holding_sign: int, deadband: float = DEADBAND) -> float:
    """Signed target notional as a fraction of equity for one pair.
    Inside the deadband the target is flat; a sign flip against an
    open position must clear 1.5x the deadband before reversing, so
    noise around zero exits instead of whipsawing."""
    if abs(gap) <= deadband:
        return 0.0
    sign = 1 if gap > 0 else -1
    if holding_sign and sign != holding_sign and abs(gap) <= deadband * 1.5:
        return 0.0
    strength = min(1.0, abs(gap) / FULL_STRENGTH_GAP)
    return sign * MAX_PAIR_FRAC * (0.4 + 0.6 * strength)


# ---------------------------------------------------------------- state

class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq = 0
        self.fills = 0
        self.emas: dict[str, dict] = {}       # symbol -> {fast, slow, at}
        self.entry_ref: dict[str, float] = {}  # symbol -> reference price
        self.cooldown_until: dict[str, float] = {}
        self.day_key = ""
        self.day_start_equity = 0.0
        self.day_halted = False
        self.trimmed_day = ""
        if path.exists():
            try:
                doc = json.loads(path.read_text())
                for key in ("seq", "fills", "emas", "entry_ref", "cooldown_until",
                            "day_key", "day_start_equity", "day_halted", "trimmed_day"):
                    if key in doc:
                        setattr(self, key, doc[key])
            except (OSError, ValueError) as exc:
                log(f"state unreadable, starting fresh: {exc}")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        doc = {key: getattr(self, key) for key in
               ("seq", "fills", "emas", "entry_ref", "cooldown_until",
                "day_key", "day_start_equity", "day_halted", "trimmed_day")}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc))
        tmp.replace(self.path)


# ---------------------------------------------------------------- prices

def kraken_pair(symbol: str) -> str:
    return symbol.split(".")[0].replace("-", "")


def fetch_mids(symbols: list[str]) -> dict[str, float]:
    """Kraken spot mid (best bid/ask average) for each pair, one call."""
    query = ",".join(kraken_pair(s) for s in symbols)
    doc = http_json(f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={query}",
                    retries=2)
    result = doc.get("result") or {}
    if not result:
        raise RuntimeError(f"Kraken ticker: {doc.get('error')}")
    mids: dict[str, float] = {}
    for symbol in symbols:
        base, _, quote_ccy = symbol.split(".")[0].partition("-")
        tick = result.get(f"{base}/{quote_ccy}")
        if tick:
            ask, bid = float(tick["a"][0]), float(tick["b"][0])
            if ask > 0 and bid > 0:
                mids[symbol] = (ask + bid) / 2.0
    return mids


def seed_emas(symbol: str) -> tuple[float, float] | None:
    """Fast/slow EMA from Kraken 1-minute OHLC closes (up to 720)."""
    doc = http_json(
        f"https://api.kraken.com/0/public/OHLC?pair={kraken_pair(symbol)}&interval=1",
        retries=2)
    series = None
    for key, value in (doc.get("result") or {}).items():
        if key != "last" and isinstance(value, list):
            series = value
    if not series or len(series) < EMA_SLOW_MIN:
        return None
    closes = [float(c[4]) for c in series if float(c[4]) > 0]
    fast = slow = closes[0]
    kf, ks = 2.0 / (EMA_FAST_MIN + 1), 2.0 / (EMA_SLOW_MIN + 1)
    for close in closes[1:]:
        fast += kf * (close - fast)
        slow += ks * (close - slow)
    return fast, slow


def update_ema(state: State, symbol: str, price: float) -> float | None:
    """Fold one minute's mid into the EMAs; return the relative gap."""
    now = time.time()
    entry = state.emas.get(symbol)
    if entry is None or now - float(entry.get("at", 0)) > 900:
        seeded = seed_emas(symbol)
        if seeded is None:
            state.emas[symbol] = {"fast": price, "slow": price, "at": now}
            return None
        fast, slow = seeded
        entry = {"fast": fast, "slow": slow, "at": now}
        state.emas[symbol] = entry
        log(f"{symbol} EMA seeded from Kraken OHLC fast={fast:.5f} slow={slow:.5f}")
    else:
        kf, ks = 2.0 / (EMA_FAST_MIN + 1), 2.0 / (EMA_SLOW_MIN + 1)
        entry["fast"] += kf * (price - entry["fast"])
        entry["slow"] += ks * (price - entry["slow"])
        entry["at"] = now
    if entry["slow"] <= 0:
        return None
    return (entry["fast"] - entry["slow"]) / entry["slow"]


# ---------------------------------------------------------------- bot

class Bot:
    def __init__(self) -> None:
        self.api = (os.environ.get("PREDICTED_API_URL") or
                    os.environ.get("CT_API_URL") or API_DEFAULT).rstrip("/")
        self.key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        self.dry_run = os.environ.get("DRY_RUN") == "1"
        if not self.key:
            raise RuntimeError("CT_API_KEY is required")
        if not COMMIT8_RE.match(self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        state_path = Path(os.environ.get(
            "STATE_PATH",
            str(Path.home() / ".local/state/sangtong-quiet-majors/state.json")))
        self.state = State(state_path)
        self.instruments: dict[str, dict] = {}
        self.instruments_at = 0.0

    def refresh_instruments(self) -> None:
        if time.time() - self.instruments_at < 3600 and self.instruments:
            return
        doc = http_json(f"{self.api}/v1/instruments?asset_class=fx",
                        api_key=self.key, retries=3)
        items = doc.get("items") or []
        self.instruments = {
            str(it["symbol"]): it for it in items
            if it.get("asset_class") == "fx" and it.get("status") == "active"
        }
        self.instruments_at = time.time()
        log(f"fx instruments listed: {len(self.instruments)}")

    def universe(self) -> list[str]:
        return [s for s in PREFERRED
                if s in self.instruments and not self.instruments[s].get("close_only")]

    def place_order(self, symbol: str, side: str, qty_text: str, why: str) -> None:
        self.state.seq += 1
        tag = f"mf1.{self.commit8}.{self.state.seq}"
        payload = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "fx",
            "side": side,
            "type": "market",
            "qty": qty_text,
            "time_in_force": "gtc",
        }
        if self.dry_run:
            log(f"DRY-RUN would {side} {qty_text} {symbol} tag={tag} ({why})")
            self.state.seq -= 1  # a preview must not burn a tag number
            return
        self.state.save()  # counter on disk before the order leaves
        try:
            accepted = http_json(f"{self.api}/v1/orders", api_key=self.key, payload=payload)
        except RuntimeError as exc:
            log(f"order refused {side} {qty_text} {symbol} tag={tag}: {exc}")
            return
        order = accepted.get("order") or {}
        filled = float(order.get("filled_qty") or 0)
        if filled > 0:
            self.state.fills += 1
            self.state.save()
        log(f"{side} {qty_text} {symbol} tag={tag} status={order.get('status')} "
            f"filled={order.get('filled_qty')} fills_total={self.state.fills} ({why})")

    def cycle(self) -> None:
        now_utc = datetime.now(timezone.utc)
        if now_utc >= RACE_END_UTC:
            log("race window over; holding whatever is open for the final mark")
            return
        self.refresh_instruments()
        account = http_json(f"{self.api}/v1/account", api_key=self.key, retries=3)
        equity = float(account.get("equity") or 0)
        if equity <= 0:
            raise RuntimeError("account equity unavailable")
        positions_doc = http_json(f"{self.api}/v1/positions", api_key=self.key, retries=3)
        positions = {str(p["symbol"]): float(p.get("qty") or 0)
                     for p in positions_doc.get("items", [])}

        day = trading_day_key(now_utc)
        if day != self.state.day_key:
            self.state.day_key = day
            self.state.day_start_equity = equity
            self.state.day_halted = False
            log(f"trading day {day} start equity {equity:.2f}")
        if (not self.state.day_halted and self.state.day_start_equity > 0
                and equity < self.state.day_start_equity * (1 - DAY_STOP)):
            self.state.day_halted = True
            log(f"DAY STOP: equity {equity:.2f} vs day start "
                f"{self.state.day_start_equity:.2f}; flattening and halting")

        symbols = self.universe()
        held = [s for s in positions if abs(positions[s]) > 0]
        watch = sorted(set(symbols) | set(held))
        mids = fetch_mids(watch) if watch else {}
        gaps = {s: update_ema(self.state, s, mids[s]) for s in watch if s in mids}

        is_open, reason = market_open(now_utc)
        phase = overnight_phase(now_utc)
        log(f"equity={equity:.2f} market={reason} phase={phase} "
            f"positions={ {s: round(q, 2) for s, q in positions.items() if q} } "
            f"gaps_bp={ {s.split('.')[0]: round(g * 10000, 1) for s, g in gaps.items() if g is not None} }")
        if not is_open or phase == "final_hold":
            self.state.save()
            return

        # Desired signed notional per pair.
        desired: dict[str, float] = {}
        for symbol in watch:
            qty = positions.get(symbol, 0.0)
            price = mids.get(symbol)
            if price is None:
                continue
            current = qty * unit_value_usd(symbol, price)
            gap = gaps.get(symbol)
            if (self.state.day_halted or phase == "holiday_flatten"
                    or symbol not in symbols or gap is None
                    or time.time() < self.state.cooldown_until.get(symbol, 0)):
                desired[symbol] = 0.0
                continue
            # Per-pair stop against the entry reference.
            ref = self.state.entry_ref.get(symbol)
            if qty and ref:
                adverse = (ref - price) / ref if qty > 0 else (price - ref) / ref
                if adverse > PAIR_STOP:
                    log(f"PAIR STOP {symbol}: price {price:.5f} vs ref {ref:.5f}")
                    self.state.cooldown_until[symbol] = time.time() + COOLDOWN_SEC
                    desired[symbol] = 0.0
                    continue
            # Fill pace: the race needs at least 10 window fills. If
            # the book is still short of that with only the final
            # trading day left, narrow the deadband so a mild trend
            # still trades (at the same small size).
            deadband = DEADBAND
            if (self.state.fills < 10
                    and now_utc >= datetime(2027, 1, 2, 22, 0, tzinfo=timezone.utc)):
                deadband = 0.0001
            frac = target_fraction(gap, 1 if qty > 0 else -1 if qty < 0 else 0,
                                   deadband)
            target = frac * equity
            if phase == "trim":
                target *= 0.5
            desired[symbol] = target
            _ = current

        # Gross cap: scale every target down together if needed.
        gross = sum(abs(v) for v in desired.values())
        if gross > MAX_GROSS_FRAC * equity:
            scale = MAX_GROSS_FRAC * equity / gross
            desired = {s: v * scale for s, v in desired.items()}

        for symbol in watch:
            if symbol not in desired or symbol not in mids:
                continue
            price = mids[symbol]
            unit = unit_value_usd(symbol, price)
            qty = positions.get(symbol, 0.0)
            current = qty * unit
            delta = desired[symbol] - current
            flattening = desired[symbol] == 0.0 and qty != 0.0
            if not flattening and abs(delta) < max(REBALANCE_FRAC * equity, 400.0):
                continue
            # Stage entries: one order moves at most MAX_ORDER_FRAC of
            # equity; exits may complete in one order.
            if not flattening:
                cap = MAX_ORDER_FRAC * equity
                delta = max(-cap, min(cap, delta))
            inst = self.instruments.get(symbol, {})
            increment = float(inst.get("qty_increment") or 1)
            min_qty = float(inst.get("min_qty") or 1)
            order_qty = floor_to_increment(abs(delta) / unit, increment)
            if flattening:
                order_qty = floor_to_increment(abs(qty), increment)
            if order_qty < min_qty or order_qty <= 0:
                continue
            side = "buy" if delta > 0 else "sell"
            if flattening:
                side = "sell" if qty > 0 else "buy"
            why = (f"target {desired[symbol]:.0f} current {current:.0f} "
                   f"gap_bp {(gaps.get(symbol) or 0) * 10000:.1f} phase={phase}")
            self.place_order(symbol, side, format_qty(order_qty, increment), why)
            if not self.dry_run:
                if flattening:
                    self.state.entry_ref.pop(symbol, None)
                elif qty == 0.0:
                    self.state.entry_ref[symbol] = price
        if phase == "trim":
            self.state.trimmed_day = day
        self.state.save()


def main() -> int:
    bot = Bot()
    poll = max(15, int(os.environ.get("POLL_SEC", "60")))
    once = os.environ.get("ONCE") == "1"
    log(f"Sangtong Quiet Majors starting commit8={bot.commit8} dry_run={bot.dry_run} "
        f"seq={bot.state.seq} fills={bot.state.fills}")
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep the bot alive across API hiccups
            log(f"cycle error: {exc}")
        if once:
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())

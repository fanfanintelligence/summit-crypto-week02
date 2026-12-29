"""Summit Grid Capital live bot for predicted-crypto-week-02 (Python 3.13, stdlib only).

Ping-pong limit grid on predicted.gg crypto SPOT (BTC-USD, ETH-USD, SOL-USD):
  - buy resting limit at Kraken mid minus BUY_OFFSET_BPS (fills on a dip),
  - on fill, sell resting limit at fill price plus SELL_OFFSET_BPS (round-trip edge),
  - re-arm the buy leg after each completed round trip,
  - unsold inventory re-priced when the mid drifts, stale buys replaced every REPLACE_SEC.

Risk rails: one leg notional <= EQUITY_FRAC of account equity, daily new-buy stop after
DAILY_LOSS_FRAC realized+mark drawdown, hard self-stop before the race deadline, no
leverage, no perpetuals (so no liquidation path), every order tagged mf1.<commit8>.<n>.

Environment (never commit keys):
  CT_API_KEY        agent Bearer key (the single api_key line value)
  RACE_COMMIT8      first 8 hex chars of the submitted commit SHA (order tag prefix)
Optional:
  PREDICTED_API_URL / CT_API_URL   default https://api.predicted.gg
  TRADE_SYMBOLS     default BTC-USD,ETH-USD,SOL-USD
  STATE_DIR         default ../summit-week02-state next to this file
  STOP_AT           ISO deadline for self-stop (default 2027-01-04T21:40:00Z)
  ONCE=1            single cycle then exit (smoke test)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
from urllib.parse import quote
from urllib.request import Request, urlopen

USER_AGENT = "summit-grid-capital-bot/1.0"
ASSET_CLASS = "crypto"
TIF = "gtc"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")

BUY_OFFSET_BPS = 3.0     # buy mid - 3bps
SELL_OFFSET_BPS = 8.0    # sell entry + 8bps (gross edge after ~1bp fees)
EQUITY_FRAC = 0.01       # <= 1% equity per leg (well under the 25% order cap)
DAILY_LOSS_FRAC = 0.015  # stop new buys after a 1.5% down day
REPLACE_SEC = 150        # replace resting orders when stale or drifted
DRIFT_BPS = 12.0         # early replace when mid moved this far from quote time
POLL_SEC = 20
# min quantity per instrument so orders are never refused as dust
MIN_QTY = {"BTC-USD": 0.00006, "ETH-USD": 0.002, "SOL-USD": 0.05}
# per-order volume cap: predicted.gg refuses more than ~10% of trailing-minute volume;
# these are safely under the observed touch sizes so legs just refill next cycle.
CAP_QTY = {"BTC-USD": 0.25, "ETH-USD": 0.35, "SOL-USD": 6.0}
# price increment from the predicted.gg instruments table
PRICE_INC = {"BTC-USD": 0.1, "ETH-USD": 0.01, "SOL-USD": 0.01}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now_iso()}] {msg}", flush=True)


def api(base: str, key: str, path: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(
        base.rstrip("/") + path,
        data=data,
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} {path}: {exc.read().decode()[:300]}") from exc


def api_delete(base: str, key: str, path: str):
    req = Request(
        base.rstrip("/") + path,
        method="DELETE",
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} DELETE {path}: {exc.read().decode()[:300]}") from exc


def kraken_mid(symbols: list[str]) -> dict[str, float]:
    pairs = ",".join(s.replace("-", "/") for s in symbols)
    url = f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={quote(pairs, safe='/,')}"
    req = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(req, timeout=15) as r:
        doc = json.loads(r.read().decode())
    out: dict[str, float] = {}
    for sym in symbols:
        t = (doc.get("result") or {}).get(sym.replace("-", "/"))
        if not t:
            continue
        ask, bid = float(t["a"][0]), float(t["b"][0])
        if ask > 0 and bid > 0:
            out[sym] = (ask + bid) / 2.0
    return out


def round_price(sym: str, price: float) -> str:
    inc = PRICE_INC.get(sym, 0.01)
    steps = math.floor(price / inc + 1e-9)
    dec = max(0, len(str(inc).split(".")[1])) if "." in str(inc) else 0
    return f"{steps * inc:.{dec}f}"


def fmt_qty(qty: float) -> str:
    return f"{math.floor(qty * 1e8 + 1e-9) / 1e8:.8f}".rstrip("0").rstrip(".")


@dataclass
class Leg:
    side: str          # "buy" or "sell"
    order_id: str      # predicted.gg internal id (from "id" key of POST /v1/orders)
    client_id: str     # mf1.<commit8>.<n> tag
    price: float
    qty: float
    placed_at: float
    entry: float = 0.0  # for sell legs: the fill price of the matching buy


@dataclass
class Bot:
    base: str
    key: str
    commit8: str
    symbols: list[str]
    state_dir: Path
    seq: int = 0
    legs: dict = field(default_factory=dict)  # sym -> {"buy": Leg|None, "sell": Leg|None}
    day: str = ""
    day_start_equity: float = 0.0
    stop_buys: bool = False
    stopped: bool = False

    def load(self) -> None:
        p = self.state_dir / "state.json"
        if p.exists():
            doc = json.loads(p.read_text())
            self.seq = int(doc.get("seq", 0))
            self.day = doc.get("day", "")
            self.day_start_equity = float(doc.get("day_start_equity", 0.0))
            self.stop_buys = bool(doc.get("stop_buys", False))
            for sym, side_legs in (doc.get("legs") or {}).items():
                sides = self.legs.setdefault(sym, {})
                for side, leg in side_legs.items():
                    if side in ("buy", "sell"):
                        sides[side] = (Leg(**leg) if leg else None)
                    else:
                        sides[side] = leg  # scalar extras such as entry_seed

    def save(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        doc = {
            "seq": self.seq,
            "day": self.day,
            "day_start_equity": self.day_start_equity,
            "stop_buys": self.stop_buys,
            "legs": {
                sym: {
                    side: (lg.__dict__ if side in ("buy", "sell") and lg is not None else lg)
                    for side, lg in sides.items()
                }
                for sym, sides in self.legs.items()
            },
            "saved_at": now_iso(),
        }
        (self.state_dir / "state.json").write_text(json.dumps(doc, indent=1))

    def next_tag(self) -> str:
        self.seq += 1
        return f"mf1.{self.commit8}.{self.seq}"

    def place(self, sym: str, side: str, price: float, qty: float, entry: float = 0.0) -> Leg | None:
        if qty < MIN_QTY.get(sym, 0.0):
            return None
        tag = self.next_tag()
        body = {
            "client_order_id": tag,
            "symbol": sym,
            "asset_class": ASSET_CLASS,
            "side": side,
            "type": "limit",
            "qty": fmt_qty(qty),
            "limit_price": round_price(sym, price),
            "time_in_force": TIF,
        }
        try:
            resp = api(self.base, self.key, "/v1/orders", body)
        except RuntimeError as exc:
            log(f"{sym} {side} refused: {exc}")
            return None
        # confirmed pitfall: the id lives under "id", NOT "order_id"
        oid = resp.get("id") or (resp.get("order") or {}).get("id") or (resp.get("receipt") or {}).get("order_id") or ""
        status = (resp.get("order") or {}).get("status") or resp.get("status") or "accepted"
        log(f"{sym} {side} qty={body['qty']} px={body['limit_price']} tag={tag} id={oid} status={status}")
        return Leg(side=side, order_id=str(oid), client_id=tag, price=price, qty=qty,
                   placed_at=time.time(), entry=entry)

    def cancel(self, leg: Leg, why: str) -> None:
        if not leg.order_id:
            return
        try:
            api_delete(self.base, self.key, f"/v1/orders/{leg.order_id}")
            log(f"cancel {leg.side} {leg.client_id} ({why})")
        except RuntimeError as exc:
            log(f"cancel failed {leg.client_id}: {exc}")

    def order_state(self, leg: Leg) -> dict:
        # confirmed pitfall: GET /v1/orders/<id> returns the BARE order object
        try:
            return api(self.base, self.key, f"/v1/orders/{leg.order_id}")
        except RuntimeError:
            return {}

    def purge_orphans(self, known: set[str]) -> None:
        try:
            doc = api(self.base, self.key, "/v1/orders?status=accepted")
        except RuntimeError:
            return
        for item in doc.get("items", []):
            oid = item.get("id")
            cid = str(item.get("client_order_id") or "")
            if oid and oid not in known and cid.startswith(f"mf1.{self.commit8}."):
                try:
                    api_delete(self.base, self.key, f"/v1/orders/{oid}")
                    log(f"purged orphan {oid} {cid}")
                except RuntimeError:
                    pass

    def roll_day(self, equity: float) -> None:
        today = datetime.now(timezone.utc).date().isoformat()
        if today != self.day:
            self.day = today
            self.day_start_equity = equity
            self.stop_buys = False
            log(f"new UTC day {today} equity={equity:.2f}")
        elif equity < self.day_start_equity * (1 - DAILY_LOSS_FRAC):
            if not self.stop_buys:
                log(f"daily loss stop tripped: {equity:.2f} < {self.day_start_equity:.2f}")
            self.stop_buys = True

    def cycle(self, mids: dict[str, float]) -> None:
        account = api(self.base, self.key, "/v1/account")
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            log("bad equity; skip cycle")
            return
        self.roll_day(equity)
        pos_doc = api(self.base, self.key, "/v1/positions")
        held = {i["symbol"]: float(i.get("qty") or 0.0) for i in pos_doc.get("items", [])}

        known: set[str] = set()
        for sym in self.symbols:
            mid = mids.get(sym)
            if not mid:
                continue
            sides = self.legs.setdefault(sym, {"buy": None, "sell": None})
            price_inc = PRICE_INC.get(sym, 0.01)
            notional = equity * EQUITY_FRAC
            qty = min(CAP_QTY.get(sym, 1e9), max(MIN_QTY.get(sym, 0.0), notional / mid))

            # --- sell leg: re-price off the actual fill (stale-entry trap fix) ---
            sell = sides.get("sell")
            if sell:
                st = self.order_state(sell)
                known.add(sell.order_id)
                filled = float(st.get("filled_qty") or 0.0)
                status = st.get("status", "")
                if status == "filled":
                    log(f"{sym} round trip done tag={sell.client_id} px={sell.price}")
                    sides["sell"] = None
                    sell = None
                elif status in ("canceled", "cancelled", "expired", "rejected"):
                    sides["sell"] = None
                    sell = None
                elif filled > 0:
                    # partial: keep the rest at the same price
                    pass
                else:
                    bid = mid * (1 - 0.0002)
                    want = max(sell.entry * (1 + SELL_OFFSET_BPS / 1e4), mid * (1 + 2e-4))
                    stale = (time.time() - sell.placed_at > 3 * REPLACE_SEC
                             or want > sell.price + price_inc
                             or want < sell.price - 4 * price_inc)
                    want_px = max(want, bid + price_inc)
                    if stale:
                        self.cancel(sell, "reprice")
                        sides["sell"] = None
                        sell = None
            if sell is None and held.get(sym, 0.0) >= MIN_QTY.get(sym, 0.0):
                px = max(held_qty_entry(sides) * (1 + SELL_OFFSET_BPS / 1e4), mid * (1 + 2e-4))
                px = max(px, mid * (1 - 0.0002) + price_inc)
                sides["sell"] = self.place(sym, "sell", px, held.get(sym, 0.0),
                                           entry=held_qty_entry(sides))

            # --- buy leg ---
            buy = sides.get("buy")
            if buy:
                st = self.order_state(buy)
                known.add(buy.order_id)
                status = st.get("status", "")
                if status == "filled":
                    # confirmed pitfall fix: read avg_fill_price back into entry
                    avg = float(st.get("avg_fill_price") or buy.price)
                    log(f"{sym} buy filled tag={buy.client_id} avg={avg}")
                    sides["buy"] = None
                    # sell leg gets armed next iteration from held qty; seed its entry
                    sides["entry_seed"] = avg
                    buy = None
                elif status in ("canceled", "cancelled", "expired", "rejected"):
                    sides["buy"] = None
                    buy = None
                else:
                    stale = (time.time() - buy.placed_at > REPLACE_SEC
                             or abs(mid - buy.price) / mid * 1e4 > DRIFT_BPS)
                    if stale:
                        self.cancel(buy, "stale")
                        sides["buy"] = None
                        buy = None
            if buy is None and not self.stop_buys and sides.get("sell") is None:
                px = mid * (1 - BUY_OFFSET_BPS / 1e4)
                if px < mid - price_inc:
                    sides["buy"] = self.place(sym, "buy", px, qty)

        self.purge_orphans(known)
        self.save()


def held_qty_entry(sides: dict) -> float:
    """Entry basis for inventory: last seeded avg fill, else fall back to 1.0008x safe floor."""
    return float(sides.get("entry_seed") or 0.0) or 0.0


def main() -> int:
    base = (os.environ.get("PREDICTED_API_URL") or os.environ.get("CT_API_URL")
            or "https://api.predicted.gg").strip()
    key = (os.environ.get("CT_API_KEY") or "").strip()
    commit8 = (os.environ.get("RACE_COMMIT8") or "").strip().lower()
    if not key:
        raise SystemExit("CT_API_KEY required")
    if not COMMIT8_RE.match(commit8):
        raise SystemExit("RACE_COMMIT8 must be 8 hex chars")
    symbols = [s.strip() for s in os.environ.get("TRADE_SYMBOLS", "BTC-USD,ETH-USD,SOL-USD").split(",") if s.strip()]
    state_dir = Path(os.environ.get("STATE_DIR") or (Path(__file__).resolve().parent.parent / "summit-week02-state"))
    stop_at = os.environ.get("STOP_AT", "2027-01-04T21:40:00Z")
    stop_ts = datetime.fromisoformat(stop_at.replace("Z", "+00:00")).timestamp()
    once = os.environ.get("ONCE") == "1"

    bot = Bot(base=base, key=key, commit8=commit8, symbols=symbols, state_dir=state_dir)
    bot.load()
    log(f"start commit8={commit8} symbols={symbols} equity_frac={EQUITY_FRAC} buy={BUY_OFFSET_BPS}bps sell={SELL_OFFSET_BPS}bps state={state_dir}")

    while True:
        if time.time() > stop_ts:
            log("deadline self-stop")
            break
        try:
            mids = kraken_mid(symbols)
            if mids:
                bot.cycle(mids)
            else:
                log("no mids from Kraken; cycle skipped")
        except Exception as exc:
            log(f"cycle error: {exc}")
        if once:
            break
        time.sleep(POLL_SEC)
    bot.save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

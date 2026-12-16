"""Alpaca paper trading + news, over plain REST."""
import os
from datetime import datetime

import requests

PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
H = {"APCA-API-KEY-ID": os.environ.get("ALPACA_KEY", "").strip(), "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET", "").strip()}


def _req(method, base, path, **kw):
    r = requests.request(method, base + path, headers=H, timeout=30, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"Alpaca {method} {path} -> {r.status_code}: {r.text[:300]}")
    return r.json() if r.text else None


def get(path, **params):
    return _req("GET", PAPER, path, params=params)


def account():
    a = get("/v2/account")
    # Paper keys only work against the paper host, but double-check the account says so.
    assert str(a.get("account_number", "")).startswith("PA"), "Refusing: not a paper account"
    return a


def lock_down():
    """Broker-side safety: no margin (so cash can't go negative) and no shorting."""
    _req("PATCH", PAPER, "/v2/account/configurations", json={"max_margin_multiplier": "1", "no_shorting": True})


def clock():
    return get("/v2/clock")


def calendar(start, end):
    return [d["date"] for d in get("/v2/calendar", start=start, end=end)]


def positions():
    return {p["symbol"]: p for p in get("/v2/positions")}


def order(oid):
    return get(f"/v2/orders/{oid}", nested="true")


def tradable(sym):
    try:
        a = get(f"/v2/assets/{sym}")
        return a["tradable"] and a["class"] == "us_equity"
    except RuntimeError:
        return False


def price(sym):
    return float(_req("GET", DATA, f"/v2/stocks/{sym}/trades/latest", params={"feed": "iex"})["trade"]["p"])


def buy_bracket(sym, qty, px, stop_pct, tp_pct, client_id):
    """Entry + stop-loss + take-profit in one order: the broker protects the position even if we go down."""
    return _req("POST", PAPER, "/v2/orders", json={
        "symbol": sym, "qty": str(qty), "side": "buy", "type": "market", "time_in_force": "gtc",
        "order_class": "bracket", "client_order_id": client_id,
        "take_profit": {"limit_price": f"{px * (1 + tp_pct / 100):.2f}"},
        "stop_loss": {"stop_price": f"{px * (1 - stop_pct / 100):.2f}"},
    })


def close(sym):
    for o in get("/v2/orders", status="open", symbols=sym):
        _req("DELETE", PAPER, f"/v2/orders/{o['id']}")
    return _req("DELETE", PAPER, f"/v2/positions/{sym}")


def sell_qty(sym, qty):
    return _req("POST", PAPER, "/v2/orders", json={"symbol": sym, "qty": str(qty), "side": "sell", "type": "market", "time_in_force": "day"})


def history():
    return get("/v2/account/portfolio/history", period="1W", timeframe="1H", extended_hours="false")


def news(start_iso, limit=50):
    raw = _req("GET", DATA, "/v1beta1/news", params={"start": start_iso, "limit": limit, "sort": "desc", "include_content": "false"})["news"]
    return [{
        "id": str(n["id"]), "headline": n["headline"], "summary": (n.get("summary") or "")[:400],
        "url": n.get("url"), "source": n.get("source", "unknown"), "author": n.get("author", ""),
        "symbols": [s.upper() for s in n.get("symbols", [])],
        "created_at": datetime.fromisoformat(n["created_at"].replace("Z", "+00:00")),
    } for n in raw]

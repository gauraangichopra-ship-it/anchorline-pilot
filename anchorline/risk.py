"""Deterministic rules. The LLM proposes; this code decides. No network calls here."""
import math
from datetime import datetime, timezone

# Rule-change emails may only touch these keys, within these bounds. Paper-only and
# "never negative cash" are not in here on purpose: no email can switch them off.
EDITABLE = {
    "max_position_pct": (float, 1, 20),
    "target_position_pct": (float, 0.5, 20),
    "min_cash_pct": (float, 0, 90),
    "max_hold_trading_days": (int, 1, 3),
    "stop_loss_pct": (float, 0.5, 25),
    "take_profit_pct": (float, 0.5, 50),
    "min_score": (float, 0, 1),
    "max_new_trades_per_day": (int, 0, 20),
    "max_news_age_hours": (float, 1, 72),
    "blocked_symbols": (list, None, None),
    "trading_paused": (bool, None, None),
    "extra_instructions": (str, None, None),
}


def trust(table, key):
    """Beta(wins+1, losses+1) mean: starts at 0.5, falls as a source keeps leading us wrong."""
    w, l = table.get(key, [0, 0])
    return (w + 1) / (w + l + 2)


def score(conviction, trust_value):
    # 0.5 trust (no history) leaves conviction unchanged; a bad source drags it down.
    return round(conviction * (0.5 + trust_value), 3)


def size(price, equity, cash, held_value, rules):
    """Whole shares (bracket orders need them), capped by position limit and cash floor."""
    if price <= 0:
        return 0
    target = equity * rules["target_position_pct"] / 100
    cap_room = equity * rules["max_position_pct"] / 100 - held_value
    cash_room = cash - equity * rules["min_cash_pct"] / 100
    budget = min(target, cap_room, cash_room) / 1.01  # 1% slippage headroom
    return max(0, math.floor(budget / price))


def gate(c, news, ctx, rules):
    """Run every pre-trade check. Returns (passed, {check: (ok, detail)})."""
    now = ctx.get("now") or datetime.now(timezone.utc)
    sym = c["symbol"].upper()
    checks = {}
    checks["1_market_open"] = (ctx["market_open"], "market open" if ctx["market_open"] else "market closed")
    in_window = rules["pilot_start"] <= ctx["today"] <= rules["pilot_end"]
    checks["2_pilot_active"] = (in_window and not rules["trading_paused"],
                                "paused" if rules["trading_paused"] else ("in window" if in_window else "outside pilot window"))
    if news is None:
        checks["3_news_provenance"] = (False, "news id not in today's fetched feed")
    else:
        age_h = (now - news["created_at"]).total_seconds() / 3600
        ok = sym in news["symbols"] and bool(news.get("url")) and age_h <= rules["max_news_age_hours"]
        checks["3_news_provenance"] = (ok, f"{sym} in story symbols={sym in news['symbols']}, url={bool(news.get('url'))}, age={age_h:.1f}h")
    thesis_ok = len(c.get("thesis", "").strip()) >= 40 and len(c.get("what_would_prove_wrong", "").strip()) >= 15
    checks["4_written_reason"] = (thesis_ok, "thesis + falsifier written" if thesis_ok else "reason too thin")
    s = score(c["conviction"], ctx["trust"])
    checks["5_conviction"] = (s >= rules["min_score"], f"score {s} vs min {rules['min_score']}")
    eligible = ctx["tradable"] and sym not in rules["blocked_symbols"] and sym not in ctx["held"]
    checks["6_eligible"] = (eligible, f"tradable={ctx['tradable']}, held={sym in ctx['held']}, blocked={sym in rules['blocked_symbols']}")
    checks["7_daily_limit"] = (ctx["opened_today"] < rules["max_new_trades_per_day"],
                               f"{ctx['opened_today']} of {rules['max_new_trades_per_day']} today")
    qty = size(ctx["price"], ctx["equity"], ctx["cash"], 0, rules)
    cost = qty * ctx["price"]
    checks["8_position_cap"] = (qty > 0 and cost <= ctx["equity"] * rules["max_position_pct"] / 100,
                                f"{qty} sh = ${cost:,.0f} ({cost / ctx['equity'] * 100:.1f}% of equity)")
    checks["9_cash_floor"] = (qty > 0 and ctx["cash"] - cost * 1.01 >= ctx["equity"] * rules["min_cash_pct"] / 100,
                              f"cash after ${ctx['cash'] - cost:,.0f}")
    return all(ok for ok, _ in checks.values()), checks, qty, s


def apply_changes(rules, changes):
    """Validate emailed rule changes against EDITABLE. Returns (new_rules, applied, rejected)."""
    new, applied, rejected = dict(rules), {}, {}
    for ch in changes:
        k, raw = ch["key"], ch["value"]
        if k not in EDITABLE:
            rejected[k] = "not an editable rule"
            continue
        typ, lo, hi = EDITABLE[k]
        try:
            if typ is bool:
                v = str(raw).strip().lower() in ("true", "yes", "1", "on")
            elif typ is list:
                v = sorted({s.strip().upper() for s in str(raw).split(",") if s.strip()})
            elif typ is str:
                v = str(raw)[:500]
            else:
                v = typ(float(raw))
                if not lo <= v <= hi:
                    raise ValueError(f"outside {lo}-{hi}")
        except ValueError as e:
            rejected[k] = f"bad value {raw!r}: {e}"
            continue
        new[k], applied[k] = v, v
    if new["target_position_pct"] > new["max_position_pct"]:
        new["target_position_pct"] = new["max_position_pct"]
    return new, applied, rejected


def trading_days_held(calendar_days, opened, today):
    """Trading days since entry, counting the entry day as day 1."""
    return sum(1 for d in calendar_days if opened <= d <= today)

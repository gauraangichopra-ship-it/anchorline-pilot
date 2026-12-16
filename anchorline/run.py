"""Entry point: python -m anchorline.run premarket|trade|exits"""
import json
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import brain, broker, mail, risk

ROOT = Path(__file__).resolve().parent.parent
RULES = Path(__file__).with_name("rules.json")
LEDGER = ROOT / "state" / "ledger.json"
EXPORT = ROOT / "docs" / "data.json"
START_EQUITY = 100_000

now = datetime.now(timezone.utc)
today = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()


def load():
    if LEDGER.exists():
        return json.loads(LEDGER.read_text())
    return {"trades": [], "rejects": [], "trust": {}, "costs": {}, "rules_history": [], "inbox": [],
            "used_news": [], "runs": [], "last_report_at": None}


def save(led, rules):
    LEDGER.parent.mkdir(exist_ok=True)
    LEDGER.write_text(json.dumps(led, indent=1, default=str))
    RULES.write_text(json.dumps(rules, indent=2) + "\n")


def add_cost(led, usd):
    led["costs"][today] = round(led["costs"].get(today, 0) + usd, 4)


# ---------- sync: learn what the broker did since last run ----------
def sync(led):
    pos = broker.positions()
    for t in led["trades"]:
        if t["status"] not in ("open", "closing"):
            continue
        o = broker.order(t["entry_order_id"])
        if o["filled_avg_price"]:
            t["entry_price"] = float(o["filled_avg_price"])
            t["qty"] = int(float(o["filled_qty"]))
        elif o["status"] in ("canceled", "expired", "rejected"):
            t["status"] = "cancelled"
            continue
        if t["symbol"] in pos or not t.get("entry_price"):
            continue
        # Position is gone: closed by our time exit, or by the broker's stop / take-profit leg.
        exit_px, why = None, t.get("exit_reason")
        if t.get("exit_order_id"):
            x = broker.order(t["exit_order_id"])
            exit_px = x["filled_avg_price"]
        else:
            for leg in o.get("legs") or []:
                if leg["status"] == "filled":
                    exit_px = leg["filled_avg_price"]
                    why = "take_profit" if leg["type"] == "limit" else "stop_loss"
        if not exit_px:
            continue
        t.update(status="closed", exit_price=float(exit_px), exit_reason=why, closed_at=now.isoformat(),
                 pnl=round((float(exit_px) - t["entry_price"]) * t["qty"], 2))
        t["pnl_pct"] = round((float(exit_px) / t["entry_price"] - 1) * 100, 2)
        # Learning: the source/event-type that led to this trade gains or loses trust.
        w, l = led["trust"].get(t["trust_key"], [0, 0])
        led["trust"][t["trust_key"]] = [w + (t["pnl"] > 0), l + (t["pnl"] <= 0)]


# ---------- inbox: Karthik's rule changes ----------
def inbox(led, rules):
    for m in mail.unread():
        entry = {"at": now.isoformat(), "from": m["from"], "subject": m["subject"], "trusted": m["trusted"]}
        if not m["trusted"]:
            entry["action"] = "ignored: not an authenticated email from Karthik's address"
            led["inbox"].append(entry)
            continue
        status = f"open trades {sum(t['status'] == 'open' for t in led['trades'])}, closed {sum(t['status'] == 'closed' for t in led['trades'])}"
        out, cost = brain.read_email(m["subject"], m["body"], rules, status)
        add_cost(led, cost)
        if out is None:
            entry["action"] = "could not parse; asked Karthik to resend"
            mail.send("Re: " + m["subject"], "I could not read this instruction reliably. Rules are unchanged; please resend it in a sentence or two.", reply_to_id=m["id"])
        elif out["is_rule_change"]:
            new, applied, rejected = risk.apply_changes(rules, out["changes"])
            if applied:
                new.update(version=rules["version"] + 1, updated_at=now.isoformat(), changed_by=f"email: {m['subject']}")
                led["rules_history"].append({"version": new["version"], "at": now.isoformat(), "subject": m["subject"],
                                             "applied": applied, "rejected": rejected})
                rules.clear(); rules.update(new)
            note = f"\n\nApplied (now rules v{rules['version']}): {json.dumps(applied)}" + (f"\nNot applied: {json.dumps(rejected)}" if rejected else "")
            mail.send("Re: " + m["subject"], out["reply"] + note, reply_to_id=m["id"])
            entry["action"] = f"rule change -> v{rules['version']}: {applied}" + (f" rejected {rejected}" if rejected else "")
        else:
            mail.send("Re: " + m["subject"], out["reply"], reply_to_id=m["id"])
            entry["action"] = "replied (no rule change)"
        led["inbox"].append(entry)


# ---------- trade: news -> Gemini proposals -> deterministic gate -> bracket orders ----------
def trade(led, rules, dry=False, queue=False):
    """dry=True: real news, real Gemini, real checks, but no orders and nothing saved (for testing while closed)."""
    clk = broker.clock()
    # queue=True (manual live test): place real paper orders while closed; Alpaca fills them at the next open.
    if not dry and not queue and not clk["is_open"] or rules["trading_paused"] or not rules["pilot_start"] <= today <= rules["pilot_end"]:
        led["runs"][-1]["note"] = "skipped trading: market closed, paused, or outside pilot window"
        return
    if last_call(rules):
        led["runs"][-1]["note"] = "final day: no new trades in the last 45 min, so every position is sold before the close"
        return
    acct = broker.account()
    equity, cash = float(acct["equity"]), float(acct["cash"])
    held = set(broker.positions()) | {t["symbol"] for t in led["trades"] if t["status"] in ("open", "closing")}
    since = (now - timedelta(hours=rules["max_news_age_hours"])).strftime("%Y-%m-%dT%H:%M:%SZ")
    used = set(led["used_news"])
    feed = [n for n in broker.news(since) if n["id"] not in used and 0 < len(n["symbols"]) <= 3]
    by_id = {n["id"]: n for n in feed}
    if not feed:
        led["runs"][-1]["note"] = "no fresh single-company news"
        return
    out, cost = brain.propose(feed[:40], rules, held, led["trust"])
    add_cost(led, cost)
    led["runs"][-1]["note"] = out["market_note"]
    if not dry:
        led["used_news"] += list(by_id)
    print(f"{len(feed)} news items -> {len(out['candidates'])} ideas. Note: {out['market_note']}")
    opened_today = sum(t["opened_at"][:10] == today and t["status"] != "cancelled" for t in led["trades"])
    for c in sorted(out["candidates"], key=lambda c: -c["conviction"]):
        sym, n = c["symbol"].upper(), by_id.get(c["news_id"])
        key = f"{n['source'] if n else '?'}/{c['event_type']}"
        ok_asset = broker.tradable(sym)
        try:
            px = broker.price(sym) if ok_asset else 0
        except RuntimeError:
            px = 0  # no quote -> sizing check fails, trade rejected
        ctx = {"market_open": True, "today": today, "now": now, "trust": risk.trust(led["trust"], key),
               "tradable": ok_asset, "held": held, "opened_today": opened_today, "price": px, "equity": equity, "cash": cash}
        passed, checks, qty, score = risk.gate(c, n, ctx, rules)
        if dry:
            print(f"\n{sym} {c['event_type']} conviction={c['conviction']} score={score} -> {'WOULD BUY ' + str(qty) if passed else 'REJECT'}")
            print(f"  news: {n['headline'] if n else '?'} | {n['url'] if n else ''}\n  why: {c['thesis']}")
            for k, (ok, d) in checks.items():
                print(f"  {'ok ' if ok else 'NO '} {k}: {d}")
            continue
        rec = {"symbol": sym, "news": {k: str(v) for k, v in n.items()} if n else None, "event_type": c["event_type"],
               "conviction": c["conviction"], "score": score, "thesis": c["thesis"], "falsifier": c["what_would_prove_wrong"],
               "trust_key": key, "rules_version": rules["version"], "checks": {k: [ok, d] for k, (ok, d) in checks.items()}}
        if not passed:
            led["rejects"].append({**rec, "at": now.isoformat(), "failed": [k for k, (ok, _) in checks.items() if not ok]})
            continue
        tid = f"AL-{today}-{len(led['trades']) + 1:03d}"
        try:
            o = broker.buy_bracket(sym, qty, px, rules["stop_loss_pct"], rules["take_profit_pct"], tid)
        except RuntimeError as e:
            led["rejects"].append({**rec, "at": now.isoformat(), "failed": [f"broker: {e}"]})
            continue
        led["trades"].append({**rec, "id": tid, "qty": qty, "ref_price": px, "entry_order_id": o["id"],
                              "status": "open", "opened_at": now.isoformat()})
        held.add(sym); opened_today += 1; cash -= qty * px


# ---------- exits: 3-trading-day limit, pilot end, and the 10% cap after price drift ----------
def last_call(rules):
    """From 14:15 ET on the last day: stop buying and sell everything (45 min of 30-minute runs before the close)."""
    return today > rules["pilot_end"] or (today == rules["pilot_end"] and now.hour * 60 + now.minute >= 19 * 60 + 15)  # UTC, EST in Dec


def exits(led, rules):
    if not broker.clock()["is_open"]:
        return
    days = broker.calendar((now - timedelta(days=14)).date().isoformat(), today)
    final = last_call(rules)
    for t in led["trades"]:
        if t["status"] != "open" or not t.get("entry_price"):
            continue
        held_days = risk.trading_days_held(days, t["opened_at"][:10], today)
        if final or held_days >= rules["max_hold_trading_days"]:
            x = broker.close(t["symbol"])
            t.update(status="closing", exit_order_id=x["id"], exit_reason="pilot_end" if final else f"time_{held_days}d")
    acct = broker.account()
    equity = float(acct["equity"])
    for sym, p in broker.positions().items():
        excess = float(p["market_value"]) - equity * rules["max_position_pct"] / 100
        if excess > 0 and not final:
            q = int(excess // float(p["current_price"])) + 1
            broker.sell_qty(sym, q)
            led["runs"][-1]["note"] = f"trimmed {q} {sym} to stay under {rules['max_position_pct']}%"


# ---------- report: the evening email to Karthik ----------
def report(led, rules, to=None):
    since = led["last_report_at"] or "1970"
    acct = broker.account()
    eq, cash = float(acct["equity"]), float(acct["cash"])
    opened = [t for t in led["trades"] if t["opened_at"] > since and t["status"] != "cancelled"]
    closed = [t for t in led["trades"] if t["status"] == "closed" and t["closed_at"] > since]
    still = [t for t in led["trades"] if t["status"] in ("open", "closing")]
    done = [t for t in led["trades"] if t["status"] == "closed"]
    L = [f"Anchorline pilot report for {today} (paper account, no real money)",
         f"Portfolio ${eq:,.0f} ({(eq / START_EQUITY - 1) * 100:+.2f}% since start), cash ${cash:,.0f}. "
         f"Completed trades so far: {len(done)}. Rules version {rules['version']}.", ""]
    L.append("BOUGHT since last report:" if opened else "BOUGHT: nothing.")
    for t in opened:
        L.append(f"- {t['symbol']} x{t['qty']} @ ~${t.get('entry_price') or t['ref_price']:.2f} [{t['id']}]\n"
                 f"  News: {t['news']['headline']} ({t['news']['source']}, {t['news']['url']})\n"
                 f"  Why: {t['thesis']}\n  Wrong if: {t['falsifier']}  (score {t['score']})")
    if not opened:
        rej = [r for r in led["rejects"] if r["at"] > since]
        notes = [r.get("note") for r in led["runs"] if r["at"] > since and r.get("note")]
        why = {}
        for r in rej:
            for f in r["failed"]:
                why[f] = why.get(f, 0) + 1
        L.append(f"  Why: {len(rej)} ideas considered, none passed every check {why or ''}. " + (notes[-1] if notes else ""))
    L += ["", "SOLD since last report:" if closed else "SOLD: nothing."]
    for t in closed:
        L.append(f"- {t['symbol']}: {t['exit_reason']}, P&L ${t['pnl']:+,.2f} ({t['pnl_pct']:+.2f}%) [{t['id']}]")
    L += ["", f"STILL OPEN: {', '.join(t['symbol'] for t in still) or 'none'}"]
    ch = [h for h in led["rules_history"] if h["at"] > since]
    if ch:
        L += ["", "RULE CHANGES followed:"] + [f"- v{h['version']} from '{h['subject']}': {h['applied']}" for h in ch]
    ignored = [m for m in led["inbox"] if m["at"] > since and not m["trusted"]]
    if ignored:
        L.append(f"\nIgnored {len(ignored)} email(s) not verifiably from you.")
    yday = sorted(led["costs"])[-1] if led["costs"] else None
    L += ["", f"Running cost: ${led['costs'].get(yday, 0):.2f} in AI calls on {yday}." if yday else "Running cost: $0.00",
          "Dashboard and every trade's receipt: https://anchorline-pilot-pink.vercel.app", "", "This is a learning exercise, not investment advice."]
    if to:  # test copy: leave last_report_at alone so the real report still covers everything
        return mail.send(f"[TEST] Anchorline pilot daily report - {today}", "\n".join(L), to=to)
    mail.send(f"Anchorline pilot daily report - {today}", "\n".join(L))
    led["last_report_at"] = now.isoformat()


# ---------- export for the dashboard ----------
def export(led, rules):
    acct = broker.account()
    try:
        h = broker.history()
        pts = [[ts, v] for ts, v in zip(h["timestamp"] or [], h["equity"] or []) if v]
    except RuntimeError:
        traceback.print_exc()
        pts = []  # chart is optional; trades and P&L still publish
    EXPORT.parent.mkdir(exist_ok=True)
    EXPORT.write_text(json.dumps({
        "generated_at": now.isoformat(), "start_equity": START_EQUITY,
        "equity": float(acct["equity"]), "cash": float(acct["cash"]), "history": pts,
        "positions": [{k: p[k] for k in ("symbol", "qty", "market_value", "unrealized_pl", "unrealized_plpc")} for p in broker.positions().values()],
        "trades": led["trades"], "rejects": led["rejects"][-60:], "trust": {k: [*v, round(risk.trust(led["trust"], k), 2)] for k, v in led["trust"].items()},
        "costs": led["costs"], "rules": rules, "rules_history": led["rules_history"], "inbox": led["inbox"][-30:],
        "runs": led["runs"][-40:], "families": json.loads((ROOT / "anchorline" / "families.json").read_text()),
    }, default=str))


def main(mode):
    rules, led = json.loads(RULES.read_text()), load()
    led["runs"].append({"at": now.isoformat(), "mode": mode})
    try:
        broker.account()  # paper-only assertion before anything else
        if mode == "setup":
            broker.lock_down()
            ok, cost = brain.ping()
            assert ok and ok.get("ok"), "Gemini key/model check failed"
            add_cost(led, cost)
        sync(led)
        inbox(led, rules)
        if mode == "premarket":
            report(led, rules)
        elif mode == "trade":
            exits(led, rules)
            trade(led, rules)
        elif mode == "tradenow":
            trade(led, rules, queue=True)
        elif mode == "testreport":
            report(led, rules, to=mail.USER)
        elif mode == "dryrun":
            trade(led, rules, dry=True)
        elif mode == "exits":
            exits(led, rules)
        elif mode == "inbox" and broker.clock()["is_open"]:
            # the 30-minute inbox run doubles as a trade pass in market hours: 3 days x 2 runs could never reach 20 trades
            exits(led, rules)
            trade(led, rules)
        led["runs"][-1]["ok"] = True
    except Exception:
        led["runs"][-1].update(ok=False, error=traceback.format_exc()[-800:])
        try:
            mail.send(f"Anchorline pilot: {mode} run failed", led["runs"][-1]["error"], to=mail.USER)
        except Exception:
            pass
        raise
    finally:
        save(led, rules)
        try:
            export(led, rules)
        except Exception:
            traceback.print_exc()  # dashboard export failing must not hide the real error


if __name__ == "__main__":
    main(sys.argv[1])

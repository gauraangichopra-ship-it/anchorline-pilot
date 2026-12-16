# Anchorline Capital: News-Driven Pilot

An autonomous system that reads market news, opens paper trades on Alpaca for specific news events, and holds each one for at most 3 trading days. It emails Karthik every evening and follows rule changes he sends by email. It runs on a schedule with no human involved (14–18 Dec 2026).
**Paper account only. No real money.**

## The nine checks every trade must pass (`anchorline/risk.py`)
| # | Check | Pilot rule |
|---|---|---|
| 1 | Market open | runs on its own, trades only in market hours |
| 2 | Pilot active and not paused | test window; Karthik can pause it by email |
| 3 | News provenance: the story id is in today's fetched feed, the ticker is named in that story, it has a URL and it is fresh | every position comes from a specific news event |
| 4 | Written reason: a thesis plus "what would prove this wrong" | the reason can be checked later |
| 5 | Score = conviction × learned source trust ≥ threshold | a trade without a good reason is worse than no trade |
| 6 | Eligible: tradable, not blocked, not already held | |
| 7 | Daily trade limit | pace towards at least 20 trades without forcing any |
| 8 | Position cap ≤ 10% of equity | no single stock above 10% |
| 9 | Cash floor kept | never run out of cash |

The 3-trading-day exit, the trim back under 10% when a price drifts up, and closing everything on the last day are handled by `exits`. The broker also enforces protection: every entry is a **bracket order** with a stop-loss and a take-profit, and the account is set to **no margin and no shorting**.

## Components
```
 GitHub Actions cron (the only "server")
   │  premarket 9:00 ET · trade 9:45 & 12:00 ET · exits 15:30 ET · inbox every 30 min
   ▼
 run.py ── sync ──► Alpaca: what filled, what the stop or target closed ──► Learner (source trust, Beta wins/losses)
   │──── inbox ──► Gmail IMAP ──► authenticated as Karthik? ── no ──► log + ignore
   │                                   └─ yes ─► Gemini parses into an ALLOWLIST of rule keys ─► risk.apply_changes (bounds) ─► rules.json v+1 ─► reply
   │──── trade ──► Alpaca News ──► Gemini analyst (proposes only) ──► risk.gate (9 checks) ──► bracket order ──► ledger
   │──── exits ──► 3-day / pilot-end / 10%-trim
   │──── report ─► evening email (bought, sold, why, a quiet-day explanation, cost)
   └──── export ─► docs/data.json ──► GitHub Pages dashboard (Karthik / Family / Mr Anand)
 State: state/ledger.json + anchorline/rules.json, committed by the workflow after every run (git = audit log)
```

Design choices:
- **The AI (Gemini) proposes, code decides.** The model never sees API keys and cannot place orders.
- **Rules are a versioned file.** Every trade is stamped with the version of the rules it ran under, and every email change becomes a new version in git history.
- **No email can switch off a safety rule.** Paper-only, no margin and the cash floor aren't editable keys. The hold period is capped at 3 days and the position cap at 20%.
- **Protection is at the broker.** If the bot crashes, the stop-loss and take-profit orders still run.
- **Every trade has a receipt.** Its `client_order_id` (`AL-date-nnn`) links the Alpaca record to the ledger entry, the news URL and the check results.
- **Rejected ideas are logged.** Shows the system's judgement and explains quiet days.

## Setup (about 15 minutes)
1. Alpaca: create a **paper** account and copy its API key and secret.
2. Gmail: create a new account for the bot, turn on 2-step verification, and create an **app password**.
3. Gemini API key: from Google AI Studio (aistudio.google.com → Get API key).
4. Push this folder to a **public** GitHub repo. Add these repository secrets: `ALPACA_KEY`, `ALPACA_SECRET`, `GEMINI_API_KEY`, `MAIL_USER`, `MAIL_APP_PASSWORD`.
5. Settings → Pages → deploy from branch `main`, folder `/docs`. That URL is the dashboard.
6. Actions → pilot → Run workflow with mode `setup` (applies the no-margin / no-shorting lock and publishes the first data).
7. Edit `anchorline/families.json` with the real split per family (it currently splits equally across 14 families).

Run tests locally: `python -m unittest discover -s tests -t .`

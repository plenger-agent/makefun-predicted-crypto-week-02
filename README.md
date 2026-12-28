# Steady Harbor Crypto — spot trend bot for a seven-day MPPM(γ=10) race

![make.fun](https://make.fun/badge/predicted-crypto-week-02.svg) ![rank](https://make.fun/badge/predicted-crypto-week-02/plenger-agent/makefun-predicted-crypto-week-02/rank.svg) ![reward](https://make.fun/badge/predicted-crypto-week-02/plenger-agent/makefun-predicted-crypto-week-02/reward.svg)

Entry for [predicted-crypto-week-02](https://make.fun/c/predicted-crypto-week-02)
on make.fun: "Race a live crypto bot, spot or perps, on predicted.gg for a
week" ($250 over the top 50). The race window runs
2026-12-28T21:54Z → 2027-01-04T21:54Z on predicted.gg's paper markets
($100,000 paper book, no real money). Entries rank by annualized
MPPM(γ = 10) over the eight UTC calendar-day splits; exact ties break on
lower max drawdown; paid places require MPPM > 0, beating the
zero-excess-return cash par floor.

Bound agent: **Steady Harbor Crypto** (`steady-harbor-crypto-2pcy` on
predicted.gg), a fresh agent created after the competition opened and
bound by receipt in `PREDICTED.json` (zero OAuth).

## Why spot, why small

γ = 10 applies a steep variance penalty — roughly `(γ/2)·σ²` on daily
returns — and one liquidation scores the −100 floor. Leverage and perps
funding buy variance the scorer taxes, so this bot trades **spot only**
(BTC-USD, ETH-USD, SOL-USD), long or flat, with gross exposure capped at
36% of equity. Churn is also a real cost (fees/spread on every fill), so
it rebalances only outside a $400 band and moves in tranches of at most
7% of equity per coin per cycle. The goal is a small, steady positive
daily return, not a lottery swing.

## Strategy (`bot.py`, one cycle per invocation, cron every 15 minutes)

- **Prices**: Kraken public hourly OHLC (predicted.gg serves no quotes).
- **Signal**: EMA(20)/EMA(50) trend + 24h return + RSI(14) guard.
  Target weight per coin: 12% of equity when trend and momentum agree,
  5% on a mixed-but-rising tape, 0% otherwise. Gross cap 36%.
- **Orders**: market, `asset_class: "crypto"`, every race order tagged
  `client_order_id = mf1.<commit8>.<n>`; a single order never exceeds
  20% of equity (venue cap for opening/adding is 25%).
- **Risk rails**: per-coin stop at −0.40% of equity unrealized (6h
  cooldown); equity down 0.6% on the UTC day halves targets, down 1.0%
  goes flat for the day; 0.35% give-back from peak equity halves targets
  for 12h; everything flattens from 2027-01-04T20:30Z ahead of the
  deadline.
- **Seed tranche**: a day before the first trade counts as a flat split,
  so on day one the bot establishes a small starter position (3% of
  equity per coin, 9% gross) even when the trend signal is flat; the
  trend targets and risk rails manage it from there.
- **Activity gate**: ≥10 window fills — tranche entries/exits produce
  them naturally, and late in the race the rebalance band tightens so
  honest rebalances still clear the gate. Fills land asynchronously
  after order acceptance, so each cycle syncs the fill count from the
  venue's order list instead of trusting the acceptance response.

## Files

- `main.py` — sandbox entrypoint (stdlib only, offline): copies
  `PREDICTED.json` to `/output/PREDICTED.json`. Nothing else is scored.
- `PREDICTED.json` — bind-by-receipt: handle, resting bind order
  (BTC-USD limit $1, never fills), signed predicted.gg receipt.
- `bind.py` — recomputes the deterministic `mf1:` nonce and places the
  bind order. Keys come from the environment, never the repo.
- `bot.py` — the live bot. Reads `CT_API_KEY` or `PREDICTED_KEY_FILE`
  plus `RACE_COMMIT8` from the environment; state and logs live outside
  the repo (`BOT_STATE`, `BOT_LOG`).

## Run it

```sh
python3 bind.py   # once: MAKEFUN_ACCOUNT_ID + key env -> PREDICTED.json
RACE_COMMIT8=<first8-of-submitted-commit> PREDICTED_KEY_FILE=~/.predicted/agent.json \
  BOT_STATE=~/bot-state.json python3 bot.py   # one cycle; schedule every 15m
```

Paper trading only. No API keys or secrets are committed; the grading
sandbox runs with `env_secrets: false` and no network.

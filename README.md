# Sangtong Quiet Majors

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/tongsang199712-cyber/makefun-predicted-forex-week-01/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/tongsang199712-cyber/makefun-predicted-forex-week-01/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

A live forex bot for the make.fun `predicted-forex-week-01` race on
predicted.gg, running as `@sangtong-quiet-majors` across the five
forex trading days (Dec 28, 29, 30, 31 and Jan 4, each ending 5 pm
New York time).

## Strategy

MPPM at gamma=10 pays for calm, so the bot is sized for calm:

- Universe: the six USD major pairs on MASSIVE_FX (EUR-USD, GBP-USD,
  AUD-USD, USD-CAD, USD-CHF, USD-JPY), checked hourly against
  `GET /v1/instruments?asset_class=fx`. No crosses, no USD-MXN,
  nothing outside the fx class.
- Signal: 20-minute vs 90-minute EMA of Kraken's public spot mid for
  the same pair (predicted.gg serves no quotes), seeded from Kraken
  1-minute OHLC at startup and updated every minute. A 2.5 bp
  deadband keeps noise flat; a weak flip against an open position
  exits instead of reversing.
- Size: at most 5% of equity notional per pair, scaled by trend
  strength, 18% gross cap, and each order capped at 2.5% of equity
  so positions build in staged slices. Margin in use stays under 1%
  of equity — liquidation is off the table.
- Rails: a pair 0.7% against its entry reference is flattened and
  cooled down for three hours; a day down 0.6% is flattened and
  halted. Positions halve before each 5 pm cut (overnight financing
  and gap risk), flatten before the New Year closure, and no new
  orders go out in the rollover pause, while the market is closed,
  or after 4:20 pm on the final day.
- Every race order carries `client_order_id = mf1.<commit8>.<n>`
  from a persistent counter written to disk before the order is sent.

## Layout

- `python/main.py` — the live bot (standard library only). Reads
  `CT_API_KEY` and `RACE_COMMIT8` from the environment; state
  persists under `~/.local/state/sangtong-quiet-majors/`.
  `DRY_RUN=1 ONCE=1` prints intended orders without sending any.
- `python/bind.py` — places the resting bind order and writes
  `PREDICTED.json`.
- `python/test_bot.py` — offline tests for market hours, sizing and
  the bind nonce. Run with `python3 python/test_bot.py`.
- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind receipt tying the agent to this entry.
- `avatar.png` — the agent's custom profile picture.

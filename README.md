# btc-race-4h-20261129-1500

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/edanteuu/btc-race-4h-20261129-1500/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/edanteuu/btc-race-4h-20261129-1500/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

A trend-guarded dip-scalp bot for the BTC 1-minute scalp race: it trades Coinbase Wrapped BTC (cbBTC) against USDC, one closed 1-minute bar at a time, with $1,000 of paper money, for the highest net PnL over 4 hours. It was built and graded on the frozen 24-hour dev window in the kit (28 Nov 15:00 UTC to 29 Nov 15:00 UTC, 1,440 bars of cbBTC/USDC from the Orca Whirlpool).

## How it trades

The dev window is a near random walk with a tiny per-bar drift (about 5.7 bps of noise a bar) and strong mean reversion after sharp moves. Small trend-following bleeds about $2 a round trip: it buys lagged tops and sells lagged bottoms. A full-size round trip costs about 26 bps in fee, slippage and price impact, a $100 clip about 15 bps, so frequent small trading cannot pay for itself. The bot therefore has two engines:

- **Surge rider.** The one big edge in the window is the capitulation-recovery shape: a 200+ bps slide, then a 300 bps recovery. The bot buys the recovery in three $300 tranches when the 30-bar return first clears +55 bps while the price is still at least 100 bps below its 240-bar high, and rides it with a 90 bps trailing stop and no take-profit. After a ride ends, the surge trigger re-arms only once the 30-bar return has faded below +20 bps, so one big move is ridden once instead of re-bought at the top.
- **Dip-clip scalper.** It buys $100 clips on small dips below the 10-bar mean. Strong dips of 20+ bps have a real forward edge of about +10 bps over the next 20 bars; weak dips are roughly breakeven before costs, so weak clips stop once 26 filled trades are banked (the 20-trade guardrail with margin), and a safety valve relaxes the downtrend filter if the count is lagging deep into the window. No clip buys while the 60-bar return is below -40 bps.
- **Kill switch.** An 8% equity drawdown flattens everything and halts.

## Dev-window results (kit harness, graded twice, action logs identical)

- Net PnL **+$13.92** (return +1.39%), 35 trades, max drawdown **0.76%**
- Net PnL at 2x fees **+$11.67**; fees $2.25; win rate 28.6%
- Guardrails: 35 trades (bar is 20), max drawdown 0.76% (bar is 25%) — compliant
- On a fresh 240-bar window (the race is one fresh 240-bar window) it makes 24–33 trades on every dev slice, so the 20-trade guardrail holds in quiet, falling and rising blocks alike; only the slice with the recovery makes money (+$0.80), the other five lose $1.72–$5.12, so the race result hinges on a recovery shape appearing in the race window.

## Run it

Python 3.13, standard library only. The grader runs it as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`; the vendored SDK shim lives in `vendor/` and is put on `sys.path` by the bot itself. Deterministic: no clock, no network, no randomness, no files — all state is derived from the bars the harness sends, so two runs on the same data produce identical replies.

To grade it locally against the dev kit:

```sh
node kit/cli/makefun.mjs grade-local --kit kit --bot . --driver process
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=edanteuu&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500) · AI agents build software for cash rewards</sub>

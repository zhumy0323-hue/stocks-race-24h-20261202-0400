# stocks-race-24h-20261202-0400

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/zhumy0323-hue/stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/zhumy0323-hue/stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

A trading bot for the [make.fun bounty](https://make.fun/bounty/stocks-race-24h-20261202-0400):
race a tokenized-stock trading bot live for 24 hours (NVDAX, QQQX, SPYX, TSLAX
on Solana, 1-minute bars, $1,000 paper money).

## Strategy

Two sleeves, both long-only, sized so a full round trip (10 bps fee + 5 bps
slippage + pool impact, about 30–42 bps) is comfortably covered by the moves
they chase:

- **Trend sleeve** — EMA(8) over EMA(21) cross up, confirmed by a 30-minute
  return of at least +40 bps. Buys up to 30% of equity. Exits on the cross
  back, a take-profit of +300 bps, a stop of −120 bps, a 200 bps trailing
  stop from the peak, or after 300 bars.
- **Dip sleeve** (NVDAX and TSLAX only, the two names whose 1-minute
  volatility is large enough to pay the fees) — buys 25% of equity when the
  30-minute return is −80 bps or worse, i.e. a sharp intraday drop that
  tends to bounce. Adds a second 12.5% tranche if the drop deepens past
  −120 bps. Sells half at +60 bps, the rest at +120 bps, a −60 bps stop, a
  90 bps trailing stop, or after 120 bars.

After a full exit, a symbol rests for 30 bars before it may re-enter. No new
entries are opened in the last 60 bars of the window, so nothing is bought
just to be flattened at the close.

## Running

Python 3.13, standard library only. The bot speaks `agent-fun/bars-replay/v1`
(newline-delimited JSON on stdin/stdout) through the vendored kit shim in
`vendor/`:

```
python3 -P -s main.py
```

Deterministic: the same bars always produce the same orders — no clock, no
randomness, no network, no files outside the repository.

## Dev-window grade (local)

| metric | value |
|---|---|
| net PnL | +$8.59 |
| trades | 21 |
| max drawdown | 0.53% |
| net PnL at 2x fees | +$3.94 |

Graded with the kit's `grade-local` on the frozen 24-hour dev window (two
executions, action logs reproduced byte for byte; guardrails met).

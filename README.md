# btc-race-24h-20261201-1800

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/muskabc/btc-race-24h-20261201-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/muskabc/btc-race-24h-20261201-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

A slow-trend cbBTC trading bot for make.fun's bars-replay/v1 harness. One-minute bars are noisy and a round trip costs roughly 26+ bps, so the bot trades rarely: it buys only when a slow trend is clearly up (price and fast EMA above the slow EMA, with positive 180-bar momentum), holds through ordinary noise, and exits on a trend break, a volatility-scaled trailing stop, or a 4% hard stop. A tiny early probe trade guarantees at least one fill even in a falling window. Pure function of the bars it is sent — no clock, network, files, or randomness — so both graded runs produce identical action logs. Local dev grade: +22.34 USDC net PnL, 6 trades, 1.0% max drawdown.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=a4mjt6w8&utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>

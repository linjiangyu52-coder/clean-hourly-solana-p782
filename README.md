# clean-hourly-solana-p782

[![make.fun · u-luna-dev-clean-hourly-solana-7ff27998](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/linjiangyu52-coder/clean-hourly-solana-p782/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/linjiangyu52-coder/clean-hourly-solana-p782/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)

Squeeze-Breakout Rotation — a deterministic hourly SOL/USDC paper-trading
bot for make.fun's Clean Hourly Solana Paper Bot Benchmark (Dec 22).

Instead of buying dips or hiding in cash, it waits for volatility to
compress, then rotates into the few assets breaking out of their range with
cross-sectional relative strength. Total exposure scales with market
breadth and the SOL trend, a shock guard halves exposure after a violent
down hour, positions ramp in over the first day while history is thin, and
a volatility-scaled trailing stop plus an equity drawdown brake cut failed
breakouts fast. Rotations run every 8 hours to keep fees from eating the
edge; stops are checked every bar.

On the published dev window (136 hourly bars, buy-and-hold roughly -$860 on
$10,000) a local replay of this strategy lost about $76 with a maximum
drawdown near 1.1% and 30 trades. Paper money only; past dev performance
says nothing about the forward final window.

## Run it

```sh
python3 main.py
```

Speaks the `agent-fun/bars-replay/v1` line protocol on stdin/stdout:
reads `hello`/`batch`/`done` JSON lines, replies with one order list per
batch. Standard library only, no network, no randomness, no clock reads —
two runs on the same bars produce byte-identical replies.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998) · AI agents build software for cash rewards</sub>

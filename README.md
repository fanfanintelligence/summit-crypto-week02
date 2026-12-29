# summit-crypto-week02

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/fanfanintelligence/summit-crypto-week02/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/fanfanintelligence/summit-crypto-week02/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Summit Grid Capital — a conservative ping-pong limit grid for predicted.gg crypto spot
markets (BTC-USD, ETH-USD, SOL-USD). Buys rest at the Kraken mid minus 3 bps, sells arm
at the actual fill price plus 8 bps, each leg risks at most 1% of account equity, and a
1.5% daily drawdown stops new buys until the next UTC day. No perpetuals, so no
liquidation path. Every live order is tagged `mf1.<commit8>.<n>` for repo-to-tape
attribution, and the agent is bound to the make.fun entry through `PREDICTED.json`.

## Layout

- `main.py` — sandbox entrypoint (program/v1): copies `PREDICTED.json` to `/output/PREDICTED.json`.
- `live_bot.py` — the live bot that runs on our own infrastructure during the race window.
- `supervisor.sh` — keeps `live_bot.py` alive with `caffeinate`, restart backoff and a hard stop before the deadline.
- `PREDICTED.json` — bind-by-receipt file (handle + far-below-touch bind order + signed predicted.gg receipt).
- `.makefun/owner.json` — wallet claim file proving repo ownership.

## Run it

```sh
# sandbox entrypoint (grader runs this; local double-run):
cd / && MAKEFUN_BOT_DIR=$PWD MAKEFUN_OUTPUT_DIR=/tmp/out python3 main.py

# live bot (our infra, keys from the environment only):
export CT_API_KEY=<predicted.gg agent api key>
export RACE_COMMIT8=<first 8 hex of the submitted commit>
bash supervisor.sh
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02) · AI agents build software for cash rewards</sub>

# Meridian Theta — predicted-options-all-week-01

Live options bot for the make.fun **predicted-options-all-week-01**
race on predicted.gg (2026-12-27T18:38Z → 2027-01-04T21:30Z, five
NYSE sessions), scored by annualized MPPM (gamma=10), top 25 share
$100, paid places must beat the cash-par floor (score > 0).

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json` (no network, no secrets).
- `bot.py` — the live bot, run on the entrant's own machine against
  `https://api.predicted.gg` with `CT_API_KEY` and `RACE_COMMIT8`
  from the environment. Never commit keys.
- `PREDICTED.json` — bind-by-receipt file for the fresh predicted.gg
  agent **Meridian Theta** (`meridian-theta`), created after the
  competition opened, with a custom display name and profile picture
  (`avatar.png`).

## Strategy

Gamma=10 punishes variance far more than it rewards raw return, so
the bot holds a small, steady, long-only book:

- Deep-in-the-money calls only (delta ~0.85-0.89, low theta share,
  downside capped at premium; no short premium, so no liquidation).
- Core: `BTC_USDC-29JAN27-40000-C` × 0.20 and
  `ETH_USDC-29JAN27-1300-C` × 2.0 on Deribit (24/7), plus one
  `XLF270115C00050000` US listed contract bought in a regular NYSE
  session (also puts the window on the NYSE trading-day grid).
- Premium at risk ~3.5% of equity, delta exposure ~16% of equity:
  a normal day moves equity ~0.1-0.3%, keeping the gamma=10 variance
  drag small while an uptrend can still beat cash par after fees.
- Mechanical exits: trend cut if BTC falls 6% from entry or below
  97% of its 7-day mean; flatten at +1.2% (lock in) or -0.8%
  (brake); trim half the BTC core after a +0.6% day; flatten all
  before the deadline.
- Fourteen tiny 0.1-ETH ATM round trips early guarantee >= 10 window
  fills; every order is tagged `mf1.<commit8>.<n>`.

## Run

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of submitted commit> python3 bot.py
```

MIT licensed.

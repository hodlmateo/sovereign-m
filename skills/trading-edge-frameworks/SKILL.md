---
name: trading-edge-frameworks
description: >-
  Use this when designing, reviewing, sizing or backtesting a trading strategy
  or desk, to apply 10 lesser-known professional frameworks (sizing, ruin,
  regimes, overfitting checks) before any trade or rule change.
---
# Trading edge frameworks

Ten real, documented frameworks that professional and quantitative traders use and most retail traders skip. None of them is a secret, and none promises profit. Use them as checks on every strategy, signal, sizing rule and backtest.

## Ground rules
- Paper first. Moving any change to real money needs the owner's explicit yes.
- Check every number against real data or a run. Never quote a return, win rate or Sharpe ratio you didn't compute.
- When a check fails, say so plainly and don't promote the strategy.

## The 10 frameworks

1. **Fractional Kelly sizing** (Kelly 1956, Thorp)
   - Kelly fraction f* = edge / odds. For a win/loss setup that's f* = p - (1-p)/b, where p is the win rate and b is the average win divided by the average loss.
   - Full Kelly is too volatile when the edge is only estimated, so size at 1/4 to 1/2 of Kelly.
   - Apply it: compute f* from the desk's real paper results. If f* is 0 or below, there's no edge, so don't trade it.

2. **Ergodicity and avoiding ruin** (Ole Peters)
   - The average outcome across many traders isn't what one account experiences over time. A bet with positive expected value can still bankrupt a single account that keeps repeating it.
   - Apply it: judge strategies on growth over time (the average of the log of returns) and on maximum drawdown, not on average return. Set a hard drawdown stop.

3. **Barbell allocation** (Nassim Taleb)
   - Put most of the capital in very safe holdings and a small slice in high-upside, limited-loss bets. Avoid the fragile middle.
   - Apply it: cap the risky sleeve as a fixed percent of equity, and make sure its worst case is known and survivable.

4. **Reflexivity** (George Soros)
   - Prices change the fundamentals they're supposed to reflect, for example through credit, funding and sentiment, which creates boom-bust feedback loops.
   - Apply it: flag trends driven by leverage, funding rates or narratives, and tighten risk when the feedback loop shows signs of reversing.

5. **Convexity and positive skew**
   - Prefer trades where the possible loss is small and capped while the possible gain is large. A low win rate can still be profitable.
   - Apply it: record the payoff shape of every setup. Reject setups where the loss is open-ended and the gain is capped (picking up pennies in front of a steamroller) unless they're explicitly hedged.

6. **Expectancy in R-multiples** (Van Tharp)
   - Measure every trade in R, the amount risked at the stop. Expectancy = (win rate × average win in R) - (loss rate × average loss in R).
   - Apply it: log the R of every paper trade. A strategy needs positive expectancy over a meaningful sample (30 or more trades as a bare minimum) before it's taken seriously.

7. **Regime detection**
   - Edges come and go as markets switch between trending and range-bound, or between calm and volatile.
   - Apply it: tag each bar with a regime, for example by realized-volatility percentile, trend strength, or a hidden Markov model. Report results per regime, and switch strategies off in regimes where they lose.

8. **Meta-labeling** (Marcos López de Prado)
   - The primary signal decides direction. A second model only decides whether to take the trade and how big, based on how likely the signal is to be right.
   - Apply it: keep the base signal simple, and train or design a filter that cuts the low-quality trades it produces.

9. **Triple-barrier labeling with purged cross-validation** (López de Prado)
   - Label each trade by which barrier it hits first: the profit target, the stop, or a time limit. When cross-validating, purge and embargo overlapping samples so no future information leaks into training.
   - Apply it: never validate on randomly shuffled time-series folds. Use walk-forward testing or purged k-fold.

10. **Deflated Sharpe ratio and the probability of backtest overfitting** (Bailey and López de Prado)
    - When many variants are tried, the best one looks good by chance. The deflated Sharpe ratio corrects for the number of trials, non-normal returns and sample length.
    - Apply it: count every variant tested, report the deflated Sharpe ratio rather than the raw one, and compare against a random-entry baseline before believing any edge.

## How to use this skill
1. For a new or changed strategy, walk through frameworks 5–10 for design and validation, then 1–3 for sizing and survival.
2. Write a short pass/fail note for each framework, with the evidence (file, run or numbers).
3. Recommend only. Promotion, rule changes and anything involving real money go to the owner for a yes.

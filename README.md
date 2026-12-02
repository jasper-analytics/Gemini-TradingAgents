# Gemini TradingAgents

**Run 4 Gemini 4 models as one hedge fund desk.**

Built on TauricResearch/TradingAgents, HKUDS/Vibe-Trading and google/adk-python. Not affiliated with Google or Tauric Research. The command-line tool is called `gemini-tradingagents`.

One command, four Gemini 4 models. Gemini 4 Neon thinks up the trade, Hydrogen backtests it, Argon argues it like a
hedge fund committee, and Carbon decides: GO, GO SMALLER or NO-GO, with entry, stop, two targets and position size.
Built on three of the most-starred open-source trading projects and Google's own agent framework.

**Requirements: Python 3.11, 3.12 or 3.13, and one Gemini API key on a Google project with billing enabled.** Windows, macOS, Linux. Market data needs no extra keys.

Billing is required: Gemini 4 Argon, Neon and Carbon have no free tier, and Hydrogen's free tier (20 requests a day) is not enough for one report. See [Cost](#cost).

```
gemini-tradingagents AAPL

 1. Neon     ─▶ the brain           thesis + test plan (TradingAgents, or Gemini directly)
 2. Hydrogen ─▶ Vibe-Trading        prices, fundamentals, news; backtests Neon's plan + walk-forward
 3. Argon    ─▶ committee           bull vs bear vs risk officer vs portfolio manager   (2 and 3 run at the same time)
 4. Carbon   ─▶ ADK judge           reads everything ─▶ GO / GO SMALLER / NO-GO + entry, stop, Target 1, Target 2
 5. Python   ─▶ hard risk rules + Jane Street rules   only stricter ─▶ position size ─▶ optional Alpaca PAPER order
```

## What it is built on

| Job | Project | Stars | License | Gemini 4 model |
|---|---|---|---|---|
| The brain: thesis and test plan | [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) | 123,757 | Apache-2.0 | `gemini-4-neon` |
| Data pack, backtests, walk-forward | [HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) | 38,915 | MIT | `gemini-4-hydrogen` |
| Investment committee (`investment_committee` preset) | [HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) | 38,915 | MIT | `gemini-4-argon` |
| Final judge | [google/adk-python](https://github.com/google/adk-python) | 22,355 | Apache-2.0 | `gemini-4-carbon` |

Optional plugin (`install.ps1 -WithHedgeFund` / `install.sh --with-hedge-fund`): [virattt/ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) (64,851 stars, MIT), an investor committee of Graham, Buffett, Munger and earnings drift on `gemini-4-argon`. It runs only when `FINANCIAL_DATASETS_API_KEY` is set (financialdatasets.ai, $20 one-time for 1,000 requests).

Stars from the GitHub API on 2026-11-25. gemini-tradingagents installs these as separate tools and calls their command lines; it copies none of their code. This repo is MIT.

## Why each model got its job

| Model | Google's description | Price per 1M tokens (in / out) | Vals Finance Index |
|---|---|---|---|
| `gemini-4-hydrogen` | fast daily driver | $1.50 / $7.50 | #3 of 46 |
| `gemini-4-argon` | flagship reasoning model | $2 / $10 until Nov 30 2026, then $4 / $20 | #4 of 46 |
| `gemini-4-neon` | between Carbon and Hydrogen | $3 / $15 | #1 of 46 (68.31%) |
| `gemini-4-carbon` | built on Argon, strongest for tasks that test the limits | $2 / $10 until Nov 30 2026, then $4 / $20 | #2 of 46 |

Prices: aistudio.google.com/docs/pricing. Rankings: vals.ai model pages. Both read on 2026-11-25. Any job can move to another model in `.env` (`GD_MODEL_COLLECTOR`, `GD_MODEL_ANALYST`, `GD_MODEL_STRATEGIST`, `GD_MODEL_JUDGE`).

## Install

Python 3.11, 3.12 or 3.13.

```
# Windows (PowerShell)
.\install.ps1

# macOS / Linux
sh install.sh
```

The installer works like pipx: each tool gets its own environment, because their dependencies clash (ai-hedge-fund pins `langchain-core<0.4`, Vibe-Trading needs `>=1.0`). `.venv` holds gemini-tradingagents and `google-adk 2.15.1`; `.tools/vibe` holds `vibe-trading-ai 0.1.19`; `.tools/aihf` holds `aihf 2.7.2` only with `-WithHedgeFund` / `--with-hedge-fund`; TradingAgents `1.0.1` comes from its official installer. gemini-tradingagents runs each tool by full path and imports none of them. Put one key in `.env`:

```
GEMINI_API_KEY=...        # aistudio.google.com
```

TradingAgents publishes Linux and macOS builds. On Windows the installer puts it inside WSL. If WSL has no Linux distribution yet, the installer prints the one command to run (`wsl --install`, once, as administrator); until then the Neon research question goes straight to Gemini and the report labels it "TradingAgents not available".

Check the setup:

```
gemini-tradingagents doctor        # which tools are installed, which keys are set (values never printed)
gemini-tradingagents models        # which model does which job
```

## Use

```
gemini-tradingagents AAPL                       # all stages, one Markdown report in reports/
gemini-tradingagents AAPL --fast                # cheapest mode (see Cost)
gemini-tradingagents AAPL --only brain,vibe     # pick stages (brain, vibe, committee, aihf); the judge always runs
gemini-tradingagents --dry-run AAPL             # print every command that would run, call nothing
gemini-tradingagents AAPL --fast --gex gex.webp --gex vex.webp   # add your GEX/VEX heatmaps (see below)
gemini-tradingagents AAPL --paper               # print the Alpaca PAPER bracket order from the latest verdict
gemini-tradingagents AAPL --paper --send        # send it to Alpaca PAPER (paper-api.alpaca.markets only)
gemini-tradingagents AAPL --paper --trail --send   # trailing-stop trade, after the fill: swap the fixed stop for a trailing stop
gemini-tradingagents audit strategy.py --report backtest.txt   # Neon lists bugs, Carbon confirms each one
```

Every run also saves the data pack (`reports/<TICKER>-<time>-datapack.json` and `.md`): Python price metrics from Yahoo Finance with their as-of date, plus Vibe-Trading's prices, fundamentals, news and backtest with sources. The committee, Neon and the judge all work from it.

Each section of the report is cut at 6,000 characters; `reports/<TICKER>-<time>-agents.md` keeps every agent's complete output. The report has the final verdict, the hard-rule checks, the judge's reasons and the conflicts it found between the three systems, the position size computed in Python, the target position with Target 1 (1R) and Target 2 (the judge's target, or 2.5R if it gave none), every tool's command and output, and the cost of the direct Gemini calls.

## Cost

Rough cost of one report at Google's list prices, measured from Vibe-Trading's token logs (each of its model calls
carries 60-110K input tokens). Google bills cached input at a lower rate, so real bills are usually lower.

| Mode | What runs | Approx. list price per report |
|---|---|---|
| `--fast` | Neon plan, Vibe-Trading 4 steps, one Argon committee call, Carbon judge | under $0.50 |
| default | Neon plan, Vibe-Trading 10 steps, Vibe-Trading 4-agent committee, Carbon judge | about $1.50-2.50 |
| `--deep` | Vibe-Trading 30 steps on 2 years of data, plus the default | several dollars |

Tuning the Vibe-Trading backtest in `.env`:

| Setting | Default | What it does |
|---|---|---|
| `GD_VIBE_MAX_ITER_FAST` | 4 | agent steps in `--fast`; if the report says "reached max iterations", raise it (10-20) |
| `GD_VIBE_MAX_STRATEGIES` | 2 | how many of Neon's strategies Vibe-Trading backtests (the report still shows all of them) |
| `GD_VIBE_YEARS` | 10 | years of daily history for the backtest, whatever Neon's plan asks (5 years left a breakout strategy at 27 trades, under the 30-trade rule) |
| `GD_VIBE_NEWS` | 0 | 1 = also fetch 14 days of headlines (costs steps) |
| `GD_MODEL_COLLECTOR` | gemini-4-hydrogen | `gemini-3.8-flash` has its own rate limit and is cheaper; use it if Hydrogen returns 429 mid-run |

A Vibe-Trading stage that finishes without any backtest numbers shows `ok (no metrics)`, and the judge treats it as no backtest. Neon is asked for exactly `GD_VIBE_MAX_STRATEGIES` strategies, so its plan and the backtest match. The report's Vibe-Trading section starts with a summary written by Python from the engine's own files (including buy-and-hold's CAGR, Sharpe and drawdown over the same dates, from the engine's equity curve, and the fees used): one block per strategy (CAGR, Sharpe, drawdown, trades, win rate, time invested, buy-and-hold over the same period, walk-forward windows), labelled in-sample.

In `--fast` (and default) runs Vibe-Trading gets a self-contained backtest brief: a ready `config.json` for the ticker (5 years plus a 220-bar warm-up, 5 bps fees, `yfinance` for US stocks, `okx` for `...USDT`), the `SignalEngine` contract, and three allowed tools (write the files, syntax-check, `backtest`). It skips the price summary the desk already computes in Python, runs with its own Python first on PATH, and uses the engine's built-in walk-forward (3 consecutive windows, checked for consistency). That walk-forward has no train/test split or embargo, so rule 15 (purged walk-forward) halves the size of any GO from these runs; `--deep` still asks for the purged version.

Every report ends with a per-stage token and price table, and the terminal prints the run's total at list price, with a warning above `GD_RUN_COST_ALERT` (default $5). Vibe-Trading is asked to run the backtests and reply `DONE`, not to report figures: Python reads every number from the engine's files, and a long Vibe write-up is kept only in `-agents.md` (`GD_VIBE_ANSWER_CHARS`, default 600), because on AMD it quoted +889% for a strategy whose engine files showed +80%. Set a budget alert on your Google Cloud project
(Billing > Budgets & alerts) before running it on a schedule.

## Hard rules

Checked in plain Python after the judge. The judge can be stricter, never looser; the final verdict is the stricter of the two.

| Rule | Default | `.env` |
|---|---|---|
| Max loss at stop per trade | 1% of capital | `GD_MAX_RISK_PCT` |
| Max position size | 20% of capital | `GD_MAX_POSITION_PCT` |
| Min reward:risk (fixed-target trades; trailing-stop trades use the backtest bar below) | 1.5 | `GD_MIN_REWARD_RISK` |
| Stop at least this many ATR(14) away | 0.5 | `GD_MIN_STOP_ATR` |
| Entry no further from last close | 3% | `GD_MAX_ENTRY_GAP_PCT` |
| Daily loss limit | 2% | `GD_MAX_DAILY_LOSS_PCT` |
| Kill switch | a file named `KILL` blocks every trade | `GD_KILL_SWITCH` |

## Jane Street rules inside

Inspired by Jane Street's public materials. Not affiliated with or endorsed by Jane Street. Jane Street offers no retail apps or accounts ([fraud and impersonation warnings](https://www.janestreet.com/fraud-and-impersonation-warnings/)).

Jane Street publishes no trading rulebook. The rules below come from its public materials (the [Probability & Markets guide](https://www.janestreet.com/static/pdfs/trading-interview.pdf), the podcast *Signals and Threads*, its tech blog), from *The Laws of Trading* (Wiley, 2019) by Agustin Lebron, a former Jane Street trader (paraphrased, as summarized in [this review](https://www.astralcodexten.com/p/your-book-review-the-laws-of-trading)), and from standard math. Only Jane Street lines are quoted word for word. Each one runs in plain Python after the judge. Like the hard rules, they can only block a trade or shrink it, never loosen it, and a missing answer counts as NO-GO. Several "half size" rules do not compound: the size is halved once.

| # | Rule | Source (exact quote, or "standard math") | What the code does |
|---|---|---|---|
| 1 | Fail closed on bad data | Jane Street, [Signals and Threads](https://signalsandthreads.com/finding-signal-in-the-noise/): "being sloppy with data science is fatal" | NO-GO if entry, stop, targets or ATR14 are missing, or the last bar is over 4 days old |
| 2 | Know why you trade | paraphrased from Agustin Lebron (ex-Jane Street), *The Laws of Trading*, 2019: know why you are trading before you trade | NO-GO without a thesis and an invalidation |
| 3 | Explain your edge | paraphrased from Lebron: if you cannot explain your edge in a few minutes, it is not a good one | NO-GO without an edge, or with more than 5 sentences |
| 4 | Who is on the other side? | Jane Street [guide](https://www.janestreet.com/static/pdfs/trading-interview.pdf): "Adverse selection is the idea that the trades you get to do are worse than they would appear" | NO-GO unless the judge names the counterparty and why they trade with you |
| 5 | Two independent yeses | repo idea (pre-trade checks) | NO-GO if Neon's plan or the Argon committee points the other way; half size if the committee is neutral, split, missing, or has no real bear case (rubber stamp) |
| 6 | Don't chase | Jane Street guide (adverse selection) | NO-GO if the entry is more than 1 ATR beyond the last close in the trade direction |
| 7 | Cool off | repo idea (kill hierarchy) | NO-GO for 24 h after 3 losses in a row in the journal |
| 8 | Keep score | standard math (Brier score, calibration) | after 20 resolved calls, the judge's probability is scaled by hit rate / predicted rate (only ever down) |
| 9 | Positive expected value after costs | Jane Street guide: "If you know the expected value of something, you should be happy to buy for less or sell for more." Paraphrased from Lebron: if your costs look negligible next to your edge, one of the two estimates is wrong | EV in R from the judge's probability minus 0.05, half out at Target 1 and half at Target 2, minus fees (10 bps) and slippage (0.1 ATR); EV <= 0 is NO-GO |
| 10 | Never pay above value | Jane Street guide (expected value above); idea from RasmusCodes/figgie-bot | NO-GO if a long's entry is above p x Target 1 + (1 - p) x stop (mirror for shorts) |
| 11 | Size by edge | standard sizing math (Kelly/Thorp) | quarter Kelly; if it allows less than the 1% rule, the size is cut; Kelly <= 0 is NO-GO |
| 12 | Take only paid risks | paraphrased from Lebron: take only the risks you are paid for and hedge the rest | any unpaid risk the judge lists (earnings, macro, unlock) halves the size |
| 13 | The model may remember the test period | Jane Street blog, [Mitigating memorization in LLMs](https://blog.janestreet.com/mitigating-memorization-in-llms/): "A model may perform well on a historical benchmark by consulting its memorized knowledge of past outcomes" | half size unless out-of-sample data runs past `GD_JS_MODEL_CUTOFF` (default 2026-01-01) |
| 14 | Edges decay | standard practice | half size if the backtest's recent half earned under 50% of the older half, lost money, or was not reported |
| 15 | Purged walk-forward | Jane Street blog, [Flex Model](https://blog.janestreet.com/flex-model-an-event-driven-feature-engineering-system/): "The same feature code ran live and in historical mode"; embargo idea from Kaggle Jane Street solutions | Hydrogen is asked for an embargo of max(lookback, holding period) bars between train and test; half size if it is shorter or not reported |
| 16 | Use liquid instruments | paraphrased from Lebron: express a risk through the most liquid instrument | position <= 1% of 20-day average dollar volume |
| 17 | Survive the unseen | paraphrased from Lebron: something that never happened can still happen | a 2 ATR gap past the stop must cost <= 3% of capital, otherwise the size is cut |
| 18 | The AI never types the order | repo ideas (pre-trade checks; one order per symbol and side) | `--paper` refuses if any order field differs from the Python-validated plan, the endpoint is not paper-api.alpaca.markets, existing position + open orders + the new order exceed the 20% cap, or an open order on the same symbol and side exists |
| 19 | Limits are frozen | repo idea (an agent may never raise limits) | limits come only from `.env`; any extra field in the judge's output is dropped, and the prompt says it may not propose changing limits or disabling the kill switch |

Every rule, its result and its numbers go into the report. Each real run appends one line to `reports/journal.csv`. `gemini-tradingagents score` resolves past calls against later daily bars (Target 1 before the stop is a win, the stop first is a loss, both in one bar is a loss) and prints the hit rate, mean predicted probability, Brier score and a calibration table. Thresholds are in `.env`: `GD_FEE_BPS`, `GD_SLIPPAGE_ATR`, `GD_P_MARGIN`, `GD_KELLY_FRACTION`, `GD_MAX_ENTRY_ATR`, `GD_MAX_ADV_PCT`, `GD_GAP_ATR`, `GD_MAX_GAP_LOSS_PCT`, `GD_MAX_DATA_AGE_DAYS`, `GD_UNPAID_RISK_CUT`, `GD_HALF_CUT`, `GD_JS_MODEL_CUTOFF`, `GD_DECAY_RATIO`, `GD_MIN_RESOLVED`, `GD_COOLOFF_LOSSES`, `GD_COOLOFF_HOURS`.

Ideas from (no code copied): [voyager67/JaneStreet-Agentic-Skills](https://github.com/voyager67/JaneStreet-Agentic-Skills) (Apache-2.0), [EnriqueKhai/JaneStreetETC22](https://github.com/EnriqueKhai/JaneStreetETC22) (BSD-3-Clause), [RasmusCodes/figgie-bot](https://github.com/RasmusCodes/figgie-bot) (MIT), [scaomath/kaggle-jane-street](https://github.com/scaomath/kaggle-jane-street) and [evgeniavolkova/kagglejanestreet](https://github.com/evgeniavolkova/kagglejanestreet) (no license; ideas only).

## Data and keys

| Stage | With only a Gemini key | Optional key |
|---|---|---|
| Vibe-Trading (data pack, committee) | US stocks via yfinance and public APIs that need no key (Yahoo, Stooq, Sina, Eastmoney); crypto via OKX public API | Finnhub, Alpha Vantage, Tiingo, FMP, FRED |
| TradingAgents | works from the data pack passed in the question | `TAURIC_API_KEY` lets it fetch filings, statements and news itself (tauric.ai) |
| ai-hedge-fund plugin | off | `FINANCIAL_DATASETS_API_KEY` (financialdatasets.ai: $20 one-time for 1,000 requests, or $200/month) or an x402 wallet |
| Judge price metrics | Yahoo Finance chart data, computed in Python | none |
| US filings for Neon and the judge | off | `SEC_USER_AGENT="Your Name your@email"`: free SEC EDGAR company facts (revenue, net income, EPS, cash, debt, cash flow; last 8 filings) |

Yahoo Finance data is for personal use. gemini-tradingagents fetches data at run time and never stores or redistributes it (`reports/` and caches are git-ignored).

## Your GEX / VEX heatmaps

Add your own options-positioning view to any run. Built for grid heatmaps such as Skylit's (a row per strike, a column per expiry, the value printed in each cell, the largest cell starred, a timestamp like "Nov 27, 12:59:59 PM ET"). Other heatmap styles and typed notes work too.

```
gemini-tradingagents AAPL --fast --gex aapl-gex.webp --gex aapl-vex.webp
gemini-tradingagents AAPL --fast --gex aapl-gex.webp --gex-note "watching 365 into Friday"
gemini-tradingagents AAPL --fast --gex levels.txt          # notes file only, no image
```

1. One vision call (`GD_MODEL_READER`, default `gemini-4-carbon`) **copies** every non-zero cell for strikes within `GD_GEX_WINDOW_PCT` (default 10%) of the last close, plus each map's timestamp, spot, expiries and starred cell. It does not interpret them.
2. **Python computes the levels** from those numbers: net GEX and VEX per strike summed across expiries, the largest positive and negative strikes above and below spot, the net value within 1.5% of spot (its sign is the gamma regime shown), and the biggest cell per expiry.
3. **Python checks the read.** A map that fails is not passed to Neon or the judge:

| Check | Default | `.env` |
|---|---|---|
| The starred cell must be the largest cell copied | otherwise flagged as incomplete, confidence low | |
| Map from an older session than the latest price bar (a Friday map is fresh until Monday's bar exists) | not used | |
| Map older than this | not used | `GD_GEX_MAX_AGE_HOURS` (96) |
| Spot on the map further than this from the last close | not used | `GD_GEX_MAX_SPOT_GAP_PCT` (5) |
| Map for another ticker (SPX map, SPY trade) | warning | |

The map time is your `--gex-asof` if given, else the time printed on the map ("ET" is read as US Eastern), else the file's modification time. A time you type with no zone counts as your computer's local time.

Maps that cover several months are also summarised by time to expiry (up to 2 weeks, 2 to 6 weeks, over 6 weeks), so a February wall does not look like it caps a two-week trade; the trailing-stop wall check uses only expiries within 6 weeks. A used map goes to Neon's brief, the data pack (so `--fast`'s one-call committee sees it) and the Carbon judge, which uses it to place the stop and targets, not as an edge in itself, and is told the maps say nothing about expiries after the last column. The default 4-agent Vibe-Trading committee only takes a ticker, so use `--fast` if you want the committee to see your maps. The hard rules and trading laws are unchanged. The report has a "Your GEX/VEX input" section with the computed levels, the map's session and any warnings. `journal.csv` gets a `gex_map` column, and `gemini-tradingagents score` compares hit rate and Brier score for calls made with and without your maps.

## Trailing-stop mode (trend trades)

A trend strategy that exits on a trailing stop or a signal has no profit target, so the 1.5 reward:risk rule cannot judge it, and a positive-GEX wall just above the price would block every trend entry. When the judge picks `exit_mode: "trailing"` it names the backtested strategy the trade follows, the initial stop, the trailing distance in ATR14 and the time stop, and Python then:

| Check | Default | `.env` |
|---|---|---|
| The strategy's backtest (costs included): trades | 30+ | `GD_TRAIL_MIN_TRADES` |
| Walk-forward windows profitable | 2 of 3 | `GD_TRAIL_MIN_WINDOW_SHARE` |
| Profit factor | 1.3+ | `GD_TRAIL_MIN_PROFIT_FACTOR` |
| Sharpe | 0.5+ | `GD_TRAIL_MIN_SHARPE` |
| Expectancy per trade (win rate x win/loss ratio - loss rate) | > 0 | |
| Size cut when the biggest positive-GEX strike in the trade's direction, expiring within 6 weeks, is within this many R of entry | 1R -> half size | `GD_GEX_WALL_R`, `GD_GEX_WALL_CUT` |

Any miss is NO-GO. Each backtest block also says whether that strategy's signal is on at the last bar (from the engine's target_positions.csv), and the judge is told to trade only a strategy whose signal is on now, and to use trailing mode, not reward:risk, for strategies that exit on a signal or a trailing stop. The EV and Kelly laws use the backtest's win rate (minus the 5% margin, and never above the judge's p) and win/loss ratio; the fair-value law does not apply without a target. `score` replays the trailing stop on the daily bars after each call (WIN = exit beyond the entry). On TradingView, 1R and 2R are drawn as reference levels and the panel says the exit is a trailing stop.

## Volatility and calendar (every run and `watch`)

The GEX/VEX map says what dealers *could* do; the volatility state says which side of it is active. Each run now adds
a Python block, given to Neon and the judge and shown in the report:

- **VIX state** from daily closes: `spike` (a one-day jump of `GD_VIX_SPIKE`, default 15%), `curl down` (a spike in
  the last 10 sessions and two closes under the 5-day peak since), `rising` (5-day change up and above the 20-day
  average), `falling` (the reverse), else `mixed`.
- **The stock's own realised volatility**, 10-day vs 30-day: falling, flat or rising.
- **Monthly expiry** (third Friday): sessions since the last and until the next; the first `GD_POST_EXPIRY_SESSIONS`
  (3) sessions after it are flagged, as is the week before it.
- **Earnings**: the next and last report dates, looked up with yfinance in Vibe-Trading's venv (no key needed). The
  `GD_EARNINGS_NEAR` (10) sessions before a report and the `GD_POST_EARNINGS` (5) after it are flagged. Pass
  `--earnings YYYY-MM-DD` if the lookup is wrong or empty; `GD_EARNINGS_LOOKUP=0` turns the lookup off.

`journal.csv` and `shadow.csv` gain `vol_state` (VIX state / stock vol trend), `vix`, `earnings_in` and `post_expiry`
columns (older files get the columns added once), so `score` can later compare outcomes by volatility state. `watch`
shows the current VIX state and the earnings/expiry flags for each ticker.

## Map features (Python, from the copied cells)

When a heatmap is read, Python now computes the structure the playbook works with and adds a `MAP FEATURES` block
to the map text (seen by Neon and the judge, and shown in the report). No extra model calls.

- **Expiry layers:** front (up to 7 days: speed, entries, stops), middle (8-30 days: drift, GEX/VEX alignment), back
  (31-90 days: whether support survives a volatility spike). Expiries beyond 90 days are ignored.
- **Active zone:** spot +/- ATR14 x sqrt(`GD_HOLD_DAYS`, 10). Nodes outside it are listed as dormant (possible
  hedges unless they grow).
- **Sizes relative to the King** (the largest absolute GEX strike): significant = `GD_NODE_SIG` (0.33) of the King or
  more; air pocket = under `GD_POCKET` (0.10).
- **Features:** the King (sign, expiry, distance in ATR), the configuration around spot (nearest significant GEX node
  below and above), floor and ceiling, GEX/VEX alignment near spot (near-term and back), VEX below/above spot per
  layer, gatekeepers, air pockets, pin zones (+GEX and +VEX at one strike), GEX polarity levels (and whether VEX flips
  at the same place), stacked opposite-sign nodes ("rug" or "slingshot", with the trigger strike), dormant nodes.

The reader is told explicitly that a cell's sign is its printed minus sign, never its colour.

## GEX/VEX read (observe mode)

Each run adds a "GEX/VEX read" section to the report, computed in Python (`playbook.py`) from the map features and
the volatility state, for the trade taken or, on a NO-GO, for each shadow candidate:

- volatility state and **phase** of the dealer loop (calm, stress, capitulation, exhaustion, vol crush);
- **configuration** and **alignment** (+GEX/+VEX, -GEX/-VEX, +GEX/-VEX, -GEX/+VEX, or VEX dominant);
- the **VEX read** (support or rug risk below spot, melting or thickening resistance above) given the vol direction;
- **strategy fit** (supported / neutral / caution / against) by strategy type (dip-buy, trend, other);
- **playbook tag**: A pit reversal, B shelf drift, C polarity pullback, D panic bounce, or none;
- **size tier** (speculative / reduced / standard / aggressive) and **reward in R to the next significant node**;
- **warnings** (rug risk, vol-spike override, sitting on a rug, trap configuration, chase, dormant King, earnings,
  post-expiry) and **revisit-if** levels.

The labels (phase, configuration, alignment, fit, playbook, size tier, reward in R, warning codes) are stored in
`journal.csv` (the judge's trade) and `shadow.csv` (each shadow candidate), and `score` reports settled shadow trades
grouped by label (n, hit rate, average R), plus the VIX state. `watch` keeps the run's floor, pit, upward polarity
levels and VEX-below sign, and flags **playbook B** (a low taps the floor and closes above it, vol not rising),
**playbook A** (price reached the -GEX pit and the VIX is curling down), **playbook C** (two closes above an upward
polarity level: buy the re-test) and a **rug-risk warning** when a strategy is long, +VEX sits below spot and the VIX
is rising or spiking. Full runs ignore today's unfinished bar during US hours, like `watch` (Vibe-Trading's own
backtest data is fetched separately, so run after the US close).

**Shelf life:** a floor or King that lives mostly in the front week (expiries within 7 days) fades once those
expire. MAP FEATURES shows how much of each is front-week and what is left after, plus the floor after the front
week; the read warns (`floor_expiring`, `king_expiring`) and never gives the aggressive tier on a fading shelf.
The aggressive tier also needs at least `GD_MIN_REWARD_RISK` (1.5) R to the next node, and any tier is cut to
"reduced" under 1R. A playbook B tag more than 0.5 ATR above the floor gets `not_at_shelf`: the entry is a tap of
the floor.

**Observe mode:** the read is not given to the judge and changes no verdict. Labels become size factors, vetoes or GO
reasons only after `score` shows they help on your tickers.

### Daily maps: `map` (reader calls only, about $0.50 per ticker)

```
.venv/bin/gemini-tradingagents map QQQ --gex reports/qqq-gex.webp --gex reports/qqq-vex.webp --gex-asof "2026-12-01 16:00 ET"
```

Reads the screenshots without a desk run, prints the options block, MAP FEATURES and the GEX/VEX read, and logs the
map in `reports/maps/SYMBOL/SESSION.json` (+ `.md`). From the second map on it compares with the last one, on
expiries still open today (an expiry that rolled off is reported as roll-off, not as a shrinking node): significant
nodes that are **GROWING** 30%+ (real positioning), **SHRINKING** 30%+ (closed out, flagged when price is within 1
ATR), **NEW**, **faded** or **FLIPPED**, the VEX change at them, and floor, ceiling and King moves. If `watch` has a
state for the ticker, it takes the new levels, so the next `watch` checks today's floor, pit and polarity levels.
Settings: `GD_NODE_GROWTH` (0.30), `GD_NODE_SIG` (0.33).
The reader copies strikes within the active zone plus 20% (between 5% and 10% of spot; `GD_GEX_WINDOW_PCT` overrides),
so dense index grids (SPX, QQQ) stay fast and within the output limit. Gemini calls wait up to `GD_HTTP_TIMEOUT`
(600) seconds. A failed read prints the error. The reader may answer with up to `GD_READER_MAX_TOKENS` (65536) tokens; an answer cut off at that limit is never cached, and the same window is read again in `GD_READER_BANDS` (3) strike bands in parallel and joined (dense grids such as QQQ), with a warning that names any band that could not be read.

### Morning routine in one command: `daily`

```
.venv/bin/gemini-tradingagents daily 2026-12-01
```

Finds every screenshot pair in `reports/` named `<ticker>-gex.<ext>` / `<ticker>-vex.<ext>`, runs `map` for each
(maps taken at `--time` New York time, default 16:00), then `watch`, and prints one summary: each ticker's regime,
King, floor and ceiling, warnings, expiry-week notes and overnight changes, the market backdrop, the day's reader cost
and the `watch` output. A screenshot not changed in the last `GD_DAILY_MAX_AGE_HOURS` (20) is skipped: it is
probably yesterday's file. `--only SPX,QQQ` limits the tickers.

### Rule changes after the 2026-12-02 AAPL run

- **Edge in a few sentences:** the law allows up to `GD_MAX_EDGE_SENTENCES` (10) sentences (the book says five).
- **Fresh signals only:** a trade that follows a backtested strategy is NO-GO when that strategy's signal is more than
  `GD_MAX_SIGNAL_AGE` (3) bars old, unless the entry is within `GD_STALE_ENTRY_ATR` (0.5) ATR of the signal bar's close:
  the backtest's edge is for entries at the signal. 0 turns it off.
- **Edge decay** is measured on the walk-forward windows the backtester reports (the latest window vs the average of
  the earlier ones) instead of cutting size because "halves" are not reported.
- **Embargo:** with fixed rules and nothing fitted (the backtester says so), there is no training period to leak into,
  so the law passes with that note instead of cutting size.
- **Stop in an air pocket:** the GEX/VEX read warns (`stop_in_air_pocket`) when the stop sits inside one.

### Daily report (`reports/daily/<session>.html`)

`daily` ends by writing one HTML page with an **Overview** tab and a tab per index and ticker (order:
`GD_REPORT_TICKERS`, default SPX, QQQ, NVDA, AAPL, MSFT, AMZN, AVGO, MU, AMD, TSLA, GOOGL, META). Overview: market
backdrop table and one row per ticker (regime, King, floor, ceiling, biggest level change, `watch` alerts, last full
run), tickers sorted by what needs attention. Each tab: the path chart (levels labelled with their main expiry), a
**level-changes** table (net GEX now vs the previous map and vs about a week earlier, on expiries still open: options
that expired by the session's close are left out), and **what to watch**: expiry-week notes, the GEX/VEX read, the
latest full run's verdict, judge's reasons, the analyst's key risks and "proven wrong if", "revisit if" conditions
(full runs up to `GD_REPORT_RUN_DAYS` (7) days old, with the agents' file name) and today's `watch` lines. Tickers
mapped in the last 7 days but not today get a tab from their last map, marked as such. Rebuild a past day's report from the logged maps, free and without reading screenshots: `report YYYY-MM-DD`. Open a tab directly with
`#AAPL` at the end of the file's address.

**Rules from the first real report (2026-11-30):** the analysis zone never reaches past the strikes the reader copied
(volatile tickers: MU's ATR is about 10% of its price), and paths that run out of mapped levels say "toward the edge
of the mapped range (positioning beyond it unknown)" instead of calling it an air pocket; Up/Down targets are the next
positive-gamma level at least 0.5 ATR beyond the trigger (negative levels speed price up, they are not targets); Base
drifts to the King only when it lies between the floor and the ceiling; one regime definition everywhere; the chart's
price axis always covers the 60 sessions shown; overlapping level labels are dropped (the table lists every level);
`GD_GEX_WINDOW_MAX` (10) raises the reader's strike window for volatile tickers (more cost).

Maps are read `GD_DAILY_WORKERS` (4) at a time; reading stops when the day's reader spend reaches `GD_DAILY_BUDGET`
(10 USD, list price) and the report names the tickers skipped. Suggested cadence: screenshots at the close of Monday
and Wednesday; `watch` every morning.

### Market backdrop (observe mode)

Every full run reads the newest logged maps of `GD_MARKET_SYMBOLS` (default `SPX,QQQ`, at most `GD_MARKET_MAX_DAYS`
(5) days old) and reports, under the GEX/VEX read, each index's regime near its price (long or short gamma), King,
floor (and whether it fades this week), ceiling and pins. A `market` label (long / short / mixed) goes into
journal.csv and shadow.csv, and a long trade gets the warning `market_short_gamma` when an index is short gamma with
no floor within 1.5 ATR. Not given to the judge; `score` shows whether it matters.

**Expiry week:** when the King or a pin zone's main expiry is within `GD_EXPIRY_WEEK_SESSIONS` (5) sessions, the read
adds "into <expiry> (n sessions): drift toward <strike>; the pull ends after that expiry".

### Path chart (`reports/maps/<TICKER>/<date>-paths.html`, and `<TICKER>-<stamp>-paths.html` for full runs)

One self-contained HTML page per map: the last 60 sessions as candles with EMA 20/50/200, the significant GEX levels
(King, floor, ceiling, secondary levels) with a strike-by-strike GEX profile, air pockets, an expected-range cone
(ATR x sqrt(days)) with the King's and pins' expiries, and three conditional paths with trigger, target and reason:
**Base** (long gamma: drift toward the King or pin into its expiry; short gamma: two-way swings), **Up** (a close
above the first level overhead) and **Down** (a close below the floor; "fast" across air pockets or negative gamma).
Path length = (distance / ATR)^2 sessions. EMAs within 0.3 ATR of a level are listed as confluence. Conditions, not
forecasts.

**Secondary levels:** when the King is 3x the next node or more (QQQ's 660 on Nov 30), King-relative thresholds hide
every other level, so MAP FEATURES lists a second tier (33%+ of the next largest node). Labels are unchanged.
A starred cell outside the active zone no longer raises a warning.

### Playbook templates: `template` (free, no model calls)

```
.venv/bin/gemini-tradingagents template AAPL AMZN GOOG MSFT AMD NVDA META QQQ
```

Backtests **playbook A, the pit reversal**, on 10 years of free daily bars (`--years N` to change): a flush of 3+ ATR
from the 20-day high, a failed continuation (a lower low that closes in the upper half of its range), an up close,
then the first down close that holds above the pit low, while the desk's VIX state is "curl down". Buy at the next
open; stop on a close below the pit low; target 2R; time stop 20 sessions; 10 bps per side. One block per ticker
(trades, win rate, average R, profit factor, CAGR, Sharpe, drawdown, buy-and-hold, 3 walk-forward windows, and
whether a signal is live now) and a pooled line: the pattern is rare, so judge it on the pooled trades (30+). It
uses only prices and the VIX; the live map adds whether the low really is a -GEX pit and where the next +GEX shelf is.
The stop is never closer than `GD_MIN_STOP_ATR` (0.5) ATR, so one gap through a hair-thin stop cannot read as -20R. The pooled line adds average return per trade and profit factor.
Settings: `GD_PIT_FLUSH_ATR` (3), `GD_PIT_TARGET_R` (2), `GD_PIT_MAX_DAYS` (20). Survivorship caveat: the tickers are
today's winners.

**Forward test:** `watch` checks the template on `GD_TEMPLATE_SYMBOLS` (default `SPY,QQQ,IWM,DIA`; empty turns it
off) after each close. A live signal is written to `shadow.csv` as a shadow trade (source "template A pit
reversal", not an order), and `score` settles it on the template's own rules: entry at the next open, stop and 2R
target checked on closes, exit at the following open, 20 sessions at most. The 10-year test passed on the broad
indexes only (profit factor 1.4-1.9) and not on single stocks or sector ETFs, so this collects out-of-sample trades
before the template gets any say.

**No-chase variant:** every `template` run also tests one rule fixed before seeing its results: skip a signal whose
close is more than `GD_PIT_VARIANT_ENTRY_ATR` (2) ATR above the pit low (the bounce has already run, so the stop
under the pit is far and the 2R target out of reach). Each ticker gets a "variant" line and there is a POOLED
VARIANT line. The live forward test keeps the original rules unless `GD_PIT_MAX_ENTRY_ATR` is set (0 = off).

**Latest walk-forward window:** a backtest whose most recent window lost money is marked LATEST WINDOW LOST MONEY,
and Python blocks a trade that follows that strategy (trailing or target exit), however good its 10-year totals
look. `GD_NEED_LAST_WINDOW=0` turns this off.

## Daily routine: `watch` (free), full runs only when it matters

A full run costs about $2, most of it Neon's research, which changes little from day to day. Each real run now saves
what a cheap recheck needs in `reports/watch/`: the backtested strategies' own code, their signal on the last bar,
your GEX levels and the judge's `revisit_if` conditions (on NO-GO the judge lists up to three: a strategy turning on,
a close beyond a level from the inputs, or an event to keep in mind).

```
.venv/bin/gemini-tradingagents watch            # every ticker with a saved run
.venv/bin/gemini-tradingagents watch AMZN AMD   # only these
```

`watch` makes no model calls. For each ticker it reruns each strategy's code on the latest daily prices (in
Vibe-Trading's venv, which has pandas), checks the judge's conditions against the closes since the run, notes any GEX
strike price has reached, and ends with "full run: SUGGESTED (why)" or "not needed today". A full run is also
suggested once the last one is `GD_WATCH_FULL_RUN_DAYS` (7) days old. Event conditions ("earnings on Feb 2") are
shown as reminders; they cannot be checked from prices. The rerun uses Yahoo's daily bars, so a signal right at its
threshold can differ slightly from the backtest's data. Run it after the US close (in Singapore: any time from about 6am to 10pm);
during US hours today's unfinished bar is ignored, so a signal never fires on half a day.

## Shadow trades: was the NO-GO right?

`score` only learns from GO calls, so a strict desk that keeps saying NO-GO never finds out whether it was right. On every NO-GO run the desk records, in `reports/shadow.csv` (never as orders):

- each backtested strategy whose signal is live on the last bar,
- the committee's direction, if it wanted a trade,
- the judge's own trade, if the judge said GO and the rules or laws blocked it.

Each is settled the same way: entry at the last close, stop `GD_SHADOW_STOP_ATR` (2) x ATR14 away (filled at the open if a bar gaps through it), otherwise exit at the close after `GD_SHADOW_DAYS` (20) trading days. A rerun of the same symbol, source and side on the same day counts once. `gemini-tradingagents score` adds a table per source (live strategy, committee, blocked judge trade): settled count, hit rate, average result in R, and the same with your GEX map. An average R above 0 means those NO-GOs gave up profitable trades.

For NO-GO reports made before shadow scoring, `gemini-tradingagents shadow-backfill` adds their shadow trades from the files each run left in `reports/` (report, `-agents.md`, `-datapack.json`). It makes no model calls and skips runs already in `shadow.csv`.

## See it on TradingView

Every run also writes `reports/<TICKER>_<time>.pine`, a Pine Script v6 indicator with that run's entry, stop, Target 1, Target 2, verdict and panel filled in:

1. Open TradingView and the Pine Editor (bottom panel).
2. Paste the whole `reports/<TICKER>_<time>.pine` file.
3. Click **Add to chart**.

It draws the levels with price tags, a RISK 1R box and a REWARD box from the signal bar, a LONG / SHORT label and a verdict panel. `gemini_tradingagents/pine_template.pine` is the same script with blank levels: paste it and type your own levels in the indicator settings.

## Paper trading

`--paper` turns the target position into Alpaca orders, whole shares, all GTC (Alpaca gives the stop and take-profit legs the entry's time in force, so a DAY order would drop the stop after the first day of a multi-week trade; an unfilled GTC entry stays open until you cancel it). Fixed-target trades: bracket orders, limit entry and stop-loss, half the shares taking profit at Target 1 and the rest at Target 2 (one share: a single bracket to Target 2). Trailing-stop trades: one OTO order, limit entry plus the initial stop; once it fills, `--paper --trail --send` cancels that stop and places Alpaca's own trailing stop on the whole position (`trail_price` = trail_atr x ATR14 from the research), and puts the fixed stop back if Alpaca refuses the trailing one. It prints by default. `--send` posts it to `https://paper-api.alpaca.markets` with `ALPACA_KEY` / `ALPACA_SECRET` from an Alpaca paper account (no deposit needed). The code contains no live-trading endpoint. It refuses dry-run results and NO-GO verdicts. Stocks only.

## Credits

- [google/adk-recipes](https://github.com/google/adk-recipes) financial-advisor sample (Apache-2.0): the data → trading → execution → risk layout.
- [kweinmeister/agentic-trading](https://github.com/kweinmeister/agentic-trading) (Apache-2.0): a risk guard with hard rules that can veto the trader.
- `mandates/committee.yaml` follows the mandate format of ai-hedge-fund's `hedge_fund/fund/example.yaml` (MIT).

Research and paper trading only. Not financial advice.

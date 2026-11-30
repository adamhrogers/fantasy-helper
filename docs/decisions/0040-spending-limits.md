# ADR 0040: Spending limits: a price table, a reservation before each call, and a limit per run

**Status:** Accepted · 2026-11-29 · builds on ADR 0038

## Decision
- **A price table in code (`brain/pricing.py`)** for each model, with the date it was last checked. A model with no price cannot be called. Money is `Decimal`, and a cost rounds up to a millionth of a dollar. Haiku's price tier is chosen by the total input, cache included.
- **Before each attempt the gateway reserves the worst case:** one token per byte of the prompt and of the schema plus 2000 for input, all priced at the dearest input rate (the most expensive of plain input, a 5-minute cache write, a 1-hour cache write and a cache read), and the full output limit for output. If that does not fit in what is left, there is no call (`OVER_BUDGET`). After the attempt the reservation is replaced by the real cost from the API's own token counts. If the counts are missing, the full reservation is charged, except after a 4xx, which costs nothing.
- **A real input larger than the estimate halts the gateway** (`INPUT_OVER_ESTIMATE`): the estimate that protects the budget was wrong, so no more calls go out. So does a real cost above the reservation (`COST_OVER_ESTIMATE`): the answer is discarded, the real cost is recorded, and nothing more is sent.
- **A key that can't be used** (either one) is `BAD_KEY`: no call, no cost.
- **A cache split that adds up to more than its total is charged in full,** as long as it has both lifetime counts and every value in it can be read. Otherwise only the total is charged (ADR 0038). `Attempt.cost_is_estimate` marks a cost that is the full reservation. `TokenUsage` and `ExecutorResponse` have no such flag, so a cost worked out from counts that contradict each other is shown as an actual cost.
- **An attempt limit below one is an error;** it never means "one call anyway".
- **One limit per run:** `FH_BRAIN_RUN_LIMIT_USD`, 1.00 by default, and it must be above zero. The model (`FH_BRAIN_MODEL`) and effort (`FH_BRAIN_EFFORT`, low or medium) are settings too.
- **`fh brain check` shows the worst-case cost and asks before it spends.** It sends made-up data only.

## Why
The cost of a call is known only afterwards, so the limit has to hold before it. Reserving the worst case means a run cannot exceed its limit even if every call goes badly. Rounding up and charging the full reservation when counts are missing keep every error on the safe side.

## Rejected
- **Tracking spend only after calls.** It can overshoot by a whole call.
- **A monthly limit in the app.** The provider's own limit covers that; this one stops a single bad run.
- **Prices fetched at run time.** A failed fetch would stop the app, and a changed page could change what it spends.

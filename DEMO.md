# Demo script (about 6 minutes)

**Before recording:** `docker compose up -d`, wait 30 s, sign in as manager once to warm the API. Browser at http://localhost:5173.
If the alerts list is empty: `docker compose run --rm --no-deps api python -m app.alerts.engine replay 72`.

1. **The problem (20 s).** "Building assets send noisy, sometimes lying sensor data. Most dashboards turn that into a confident number anyway. Nectar Pulse separates 'is the asset sick' from 'can I trust the data'."
2. **Portfolio (60 s).** Chips: critical / watch / good / not scored. Point at a generator showing **Not running**, not a fake 100. Click **PU-B2-02**.
3. **Asset detail (60 s).** Score ~32, 80% failure risk within 72 h, ~57 h to failure. Chart: the decline, with line **breaks** where there was no trustworthy data. "Why this score": vibration. Mention the model + rules: the rule layer catches faults the model has never seen.
4. **Alerts (60 s).** The PU-B2-02 and its chiller appear under **one incident**, rooted at the pump (cascade pump -> chiller -> AHU). Open the explanation: cause, 3 checks, skills, tools, and whether it was written by rules or the LLM. "The LLM may only describe evidence the model gave it; otherwise we fall back."
5. **Work order (90 s).** Create work order from the alert -> priority `high`. Assign to the technician. Open a **second tab**, try to assign there: yellow banner "changed by someone else" (optimistic locking, E21). Sign in as technician: start, close as Fixed with short notes (rejected), then with real notes. The alert resolves itself; the asset's maintenance history shows the events.
6. **Robustness (45 s).** Show `/docs`, the test count (114 passing), the stale banner on an asset page (data has stopped: we say so instead of showing a calm score). Mention: duplicate-proof ingest, dead-letter queue, backfill that never alerts.
7. **Close (15 s).** Honest limits: static demo data, one model, no scheduled retraining. What I'd do next: replay live failures, retrain on closed work orders.

**Likely questions:** why not just thresholds? (baselines per mode + ambient; thresholds fire on heat waves) - why HistGradientBoosting? (tabular, small data, SHAP, no GPU) - how do you know it works? (leave-asset-out CV, time hold-out, 8/8 strong events, 0.0007 false-alarm rate) - what if the LLM lies? (grounding check + template) - two users edit the same work order? (version column, 409).

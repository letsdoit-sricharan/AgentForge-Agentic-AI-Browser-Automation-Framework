# AgentForge: Build Plan (start → deployment)

**Goal:** a hybrid AI agent that turns a plain-English request into a completed task on a website, using plugins as tools. Code does the work; the LLM handles understanding, choosing and recovering; a human approves anything irreversible.

**How we work:** one module at a time. Each module has a goal, what gets built, its tests, and a "done when" check. A module is finished only when its tests pass and you have reviewed it. You commit; Claude does not.

---

## Ground rules (apply to every module)

1. **Never run the commit phase (seats → payment) against a live site.** Live runs are read-only (explore phase), only with your explicit approval.
2. **Tests run offline by default:** mocked LLM, local fixture pages, no API keys needed.
3. **Use the project venv** (`backend/.venv`, Python 3.13). Never the system Python 3.9.
4. **No secrets in code, logs, tests or commits.** Keys come from `.env` only.
5. **Every module leaves the full test suite green** (except tests explicitly marked as known failures).

## Testing levels

| Level | What it checks | Speed | Runs in CI |
|---|---|---|---|
| Unit | One class or function, everything else mocked | ms | Yes |
| Integration | Several parts together, e.g. orchestrator + steps + fixture pages | seconds | Yes |
| End-to-end (offline) | API → agent → browser → fixture site → result | seconds | Yes |
| Evaluation | Success rate, cost and steps over a scenario set | minutes | Nightly / on demand |
| Live smoke | Explore phase only, against the real site | minutes | Never; manual, with approval |

---

## Phase A: Foundation

### M0. Environment and cleanup (size: S)
- **Build:** pin Python ≥3.10 in `pyproject.toml`; `.env.example`; remove unused `langgraph`/`langchain`; delete the 116 debug screenshots in `backend/` and stop steps writing there (write to `artifacts/` instead, ignored by git); add `ruff` lint + format; one command to run tests.
- **Tests:** existing suite runs green under the venv.
- **Done when:** a fresh clone can install and run all tests offline with one documented command.

### M1. CI pipeline (size: S)
- **Build:** GitHub Actions running lint + unit + integration tests with Playwright Chromium, no secrets.
- **Tests:** the CI run itself.
- **Done when:** every push shows a pass or fail badge.

## Phase B: Reliable core

### M2. Safety gate (size: S) — highest priority
- **Build:** steps declare `irreversible = True`; the orchestrator refuses to run them without an approval tied to that job; dry-run mode is the default; BookMyShow payment and ticket steps are marked irreversible.
- **Tests:** irreversible step blocked without approval; approval for job A doesn't unlock job B; dry run stops before the first irreversible step; the current failing safety test passes.
- **Done when:** it is impossible to reach payment without an explicit approval call.

### M3. Step contract (size: M)
- **Build:** every step has `precondition()`, `run()`, `postcondition()`, a timeout and a structured result (`ok` / `failed(reason)` / `needs_input(question)`); replace the 39 `except Exception: pass` with real error types; replace `print()` with the logger.
- **Tests:** unit tests for the contract; a step whose postcondition fails is reported as failed, never as success.
- **Done when:** all BookMyShow steps follow the contract.

### M4. Job state machine and persistence (size: M)
- **Build:** job states `QUEUED → RUNNING → AWAITING_INPUT / AWAITING_APPROVAL → COMPLETED / FAILED / CANCELLED`; save a checkpoint after each step (SQLite for dev, Postgres for prod); resume from a checkpoint; cancel a running job.
- **Tests:** illegal state transitions rejected; restart the server mid-job and resume; cancel stops at the next step boundary.
- **Done when:** no job state lives only in memory.

### M5. Offline fixture site (size: M)
- **Build:** saved copies of each BookMyShow page (home, city popup, search, movie, theatres, shows, seat map), served locally; plugin base URL comes from config so tests point at fixtures.
- **Tests:** the whole explore workflow runs end-to-end against fixtures.
- **Done when:** the full workflow is testable without internet.

## Phase C: The BookMyShow plugin done properly

### M6. Explore / commit split (size: M)
- **Build:** an explore workflow (read-only) that collects options: shows, theatres, times, prices, available adjacent seats; a commit workflow (seat select → contact → approval → payment) that starts only from a chosen option.
- **Tests:** explore returns structured options from fixtures; commit cannot start without a chosen option.
- **Done when:** a user can see real options before anything is reserved.

### M7. Selection logic as constraint solving (size: S)
- **Build:** fix the Phase 1 rules: no substitution; unavailable vs ambiguous vs selected; adjacent seats for N tickets; time window and price limit.
- **Tests:** the 2 failing Phase 1 tests pass; table-driven cases (sold out, preferred theatre missing, two matching movies, not enough adjacent seats).
- **Done when:** every outcome is one of selected / ambiguous (ask) / unavailable (explain).

## Phase D: The AI layer

### M8. LLM provider layer (size: S)
- **Build:** one `LLMClient` interface (structured output into pydantic models, timeouts, retries, token and cost counting); an OpenAI-compatible implementation covering free hosted providers (Gemini, Groq, OpenRouter; no local models); a fake client for tests; per-job LLM budget.
- **Tests:** schema validation; budget exceeded → graceful fallback; no network in tests.
- **Done when:** nothing outside this module imports `openai` directly.

### M9. Understanding and clarification (size: M)
- **Build:** request → structured task (slot filling); detect missing or ambiguous slots and generate one clear question; merge the user's answer back in; the rule-based fallback stays.
- **Tests:** a table of 40+ phrasings (dates like "tomorrow", "this Friday", counts in words, typos) for the fallback; mocked LLM for the LLM path; missing city → asks for city.
- **Done when:** incomplete requests produce a question, never a guess.

### M10. Plugin manifests and routing (size: M)
- **Build:** each plugin publishes a manifest (name, description, input schema, irreversible steps); a router picks the plugin (LLM, with a keyword fallback); **a second, simple plugin** to prove the abstraction is not BookMyShow-shaped.
- **Tests:** routing table (movie request → BookMyShow, other request → plugin 2, unknown → "I can't do that yet"); second plugin's workflow runs against its own fixtures.
- **Done when:** adding a plugin needs no changes to the core.

### M11. Failure recovery (ReAct) (size: L)
- **Build:** when a step fails, send the LLM an observation (screenshot + simplified page structure + the step's goal); it can only choose from a small safe action set (click, type, scroll, close popup, wait); code verifies the postcondition; fixes that work are cached per site; hard caps on attempts and cost; recovery is **never** allowed on irreversible steps.
- **Tests:** fixture pages with renamed buttons and surprise popups; recovery succeeds via the fake LLM; cached fix reused without an LLM call; recovery refused on irreversible steps.
- **Done when:** a changed selector is fixed automatically and the second run needs no LLM.

## Phase E: Product

### M12. Conversation API (size: M)
- **Build:** `POST /tasks` (request), `GET /tasks/{id}` (state), `POST /tasks/{id}/answer` (clarification), `POST /tasks/{id}/choose` (option), `POST /tasks/{id}/approve`, `POST /tasks/{id}/cancel`, SSE progress stream.
- **Tests:** a full conversation through the API with stubs: ask → answer → options → choose → approve (dry run) → done.
- **Done when:** the API covers every state of the job machine.

### M13. Frontend (size: M)
- **Build:** the existing React app becomes a chat view: request box, clarifying questions, option cards with prices, an approval dialog, live step progress with screenshots.
- **Tests:** component tests; one browser end-to-end test against the backend in dry-run mode.
- **Done when:** a user can go from request to approval screen without touching the API.

### M14. Guardrails and observability (size: S)
- **Build:** max ticket price; per-job time and LLM-cost caps; idempotency (never repeat a commit step that already succeeded); structured logs; a per-job trace with screenshots; basic metrics (success rate, duration, cost).
- **Tests:** each cap triggers correctly; retrying a completed commit step is a no-op.
- **Done when:** every job has a readable trace and can't exceed its limits.

## Phase F: Measure

### M15. Evaluation harness (size: M)
- **Build:** 30–50 scenarios (easy, ambiguous, sold out, typos, broken pages); a runner over fixtures; a report with success rate, clarification accuracy, steps, LLM calls, cost, time; compare rules-only vs hybrid.
- **Tests:** the harness runs in CI on a small subset; the full run is on demand.
- **Done when:** you have numbers for the project report.

## Phase G: Ship

### M16. Security hardening (size: M)
- **Build:** API authentication (one user per job); rate limiting; secrets only from the environment; no payment data ever stored; site logins (if needed) in an encrypted store; review terms of use for each site automated.
- **Tests:** unauthenticated requests rejected; user A can't see or approve user B's job; logs contain no secrets.
- **Done when:** a basic security review passes.

### M17. Deployment (size: M)
- **Build:**
  - backend Docker image on the official Playwright base image, headless in production;
  - browser jobs move from FastAPI background tasks to a **separate worker** with a queue (Redis + a worker library), so the API stays responsive and browsers can be scaled;
  - `docker-compose` for local (API, worker, Postgres, Redis, frontend) with real passwords from `.env`, not `postgres/postgres`;
  - health checks; migrations;
  - deploy to one VM or a container host; CI builds and deploys on tagged releases.
- **Tests:** smoke test against the deployed instance in dry-run mode; restart the worker mid-job and the job resumes.
- **Done when:** a tagged release deploys automatically and passes the smoke test.

## Later (after deployment)

- **M18. Preference memory:** remember preferred theatres, seats, language and budget; fill missing slots from the profile.
- **M19. Watch-and-act:** "tell me when tickets open"; scheduled read-only checks, then notify.

---

## Order and dependencies

```
M0 → M1 → M2 → M3 → M4 → M5 → M6 → M7
                          │
                          └→ M8 → M9 → M10 → M11
                                               │
           M12 (needs M4, M6, M9) → M13 → M14 → M15 → M16 → M17 → M18, M19
```

**Milestones**
- **After M7:** a safe, reliable, fully tested BookMyShow workflow without any LLM.
- **After M11:** the full AI agent works offline.
- **After M15:** measured results you can present.
- **After M17:** deployed.

## Progress

| Module | Status | Tests | Notes |
|---|---|---|---|
| M0 | Done (awaiting review) | 351 passed, 2 skipped, 3 xfail (known bugs: M2, M7) | Lint baseline = real errors only; style rules + F841 tighten in M3. Action Library tests are print-style smoke tests: rewrite with asserts in M3. `InitiatePaymentStep` ignores `wait_for_payment_page` result (fix in M2/M3). |
| M1 | Done | First GitHub run green (commit 53aa6f4); network guard verified to fail a run that leaks | `.github/workflows/ci.yml`, Python 3.10 + 3.13, Chromium, no secrets. Network guard in `conftest.py`. Frontend CI deferred to M13 (no ESLint config, Node not installed locally). |
| M2 | Done (awaiting review) | 385 passed, 2 skipped, 2 xfail (M7 only); 31 new safety tests; former M2 known failure now passes | Gate in `app/plugin_framework/safety.py`, enforced inside every BookMyShow step (not only the orchestrator), so no caller can bypass it. Workflow also halts on known payment/contact/ticket step names if a flag is missing. Payment/ticket steps removed from `BookingWorkflow`. API: `dry_run` defaults true; `POST /api/bookings/{id}/approve`. Limits: approvals are in memory (M4 persists them); approval must arrive before the job reaches the step, since jobs can't pause yet (M12). |
| M3 | Done (awaiting review) | 447 passed, 2 skipped, 2 xfail (M7 only); 21 contract tests + 67 action tests | Contract in `BaseBookMyShowStep`: gate → `precondition()` → `perform()` (the plan's `run()`, name kept) under `timeout_seconds` (120s default, 330s for `monitor_payment`) → `postcondition()`. `StepResult.ok/failed/needs_input`; workflow pauses on `needs_input` (BLOCKED, no recovery). All 16 steps on the contract (`OpenHomepageStep` migrated; its `verify_loaded()` is now a postcondition). 39 silent `except: pass` → 0: screenshots via `save_screenshot`, probes catch `BROWSER_ERRORS` only. No `print()` in production code. Lint now enforces F841 + bugbear. Fixed: `InitiatePaymentStep` reported success when the payment page never loaded; unguarded screenshots in `select_city`/`search_movie`/`contact_details` could fail a step after it succeeded; LLM monitor crashed reading `url` of a closed page. 26 print-only action scripts replaced by `app/actions/tests/test_action_contract.py`. Per-step postconditions beyond `open_homepage` are written with the offline fixture site (M5), where they can be tested. |
| M4 | Done (awaiting review) | 526 passed, 2 skipped, 2 xfail (M7 only); 79 job tests | `app/jobs/`: `JobState` + transition table (waiting states return to QUEUED to resume; RUNNING → QUEUED only for restart recovery); SQLAlchemy `JobStore` on `DATABASE_URL` (SQLite dev, Postgres by URL), every transition validated in one transaction + audit row; `JobRunner` with injected executor. Workflow hooks: `resume_from`, `booking_state` (restored via `booking_state_from_dict`), `job_control` (cancel check + checkpoint at each step boundary). Approval, dry-run flag, answers, pending cancel all in the DB; the approval registry is rehydrated per run. Restart: interrupted job re-queued and resumed from its checkpoint (the interrupted step reruns), except one interrupted inside an irreversible step → FAILED, never auto-resumed. New endpoints `/answer`, `/cancel`. Not done: event history still in memory (feed, not state); no schema migrations (`create_all`); resume restores the browser by URL only (best effort on the live site, verify with M5 fixture site); frontend doesn't show the new states yet (M13). |
| M5 | Done | 540 passed, 0 skipped, 3 xfail (M7 only); 16 fixture-site tests | `tests/fixture_site/`: synthetic local site (stdlib HTTP server, made-up catalogue, schedule relative to today) with the plugin's URL scheme and DOM hooks: city popup, search modal, movie page + rating/format sheets, date strip + theatres + showtimes (SPA date switch), ticket-count popup + Konva-style seat canvas (local shim, no CDN). Not copies of the real pages (copyright, staleness, third-party scripts). `BOOKMYSHOW_BASE_URL` setting; `HEADLESS` now wired into the job executor; stage classifier no longer requires the bookmyshow.com host. E2E: full explore run via JobRunner + production executor (dry run, stops before contact_details, seats L5/L6 verified, exact page sequence), and restart mid-job resumes on the restored seat page (closes the M4 open point). Bugs found and fixed: `MoviePage.select_movie` JS had a raw newline (SyntaxError: search could never pick a movie); `apply_observation` erased the verified city/movie on pages that don't show them. Removed: `app/static/mock_bms.html` (loaded Konva from unpkg) and two skipped live-site print tests. Open: seat policy fails on any realistic map without a narrowing preference (xfail, M7); `checkout_page.fill_contact_details` interpolates email/phone into JS (fix in M6); fixture does not model BMS auto-selecting adjacent seats; showtime/seat clicks are observed with no wait (works on the fixture's synchronous SPA, may race on the live site); full runs take ~16 s due to fixed polling deadlines in page objects. |
| M6 | Done | 581 passed, 0 skipped, 3 xfail (M7 only); 35 unit/API + 8 browser tests | `explore_workflow` (read-only: homepage → city → movie → date → `collect_options`) lists every show for the date (theatre, time, availability, price only if shown, `matches_request`) with a stable `option_id`, and opens up to `max_seat_maps` (default 3, max 10) seat maps, matching shows first: categories, prices, free seats, runs of adjacent free seats. It never clicks a seat and has no irreversible step. `commit_workflow` (`open_chosen_show` → `choose_seats` → skip food → contact → verify) starts from ONE explored option: opens its seat URL directly, refuses a page showing another theatre/time/date, selects exactly the chosen seats (`select_named_seats`: no substitution) and stays behind the safety gate. API: `POST /api/bookings/explore`, `GET /{id}/options`, `POST /{id}/commit` (`option_id` + exact `seats`; the option is taken from the stored explore result, never from the request body; 409 if the explore is not completed, 422 if the option/seats cannot be committed). The one-shot `POST /api/bookings/` stays until the frontend moves (M13). Executor runs `job.workflow`. Fixes: `verify_booking` clicks Continue/Pay but was not irreversible (a restart during it would have re-run it): now gated; `CheckoutPage.fill_contact_details` spliced email/phone into JS (an apostrophe broke it) and logged them: now passed as a script argument, not logged. Shared e2e fixtures in `tests/e2e/fixtures.py` via root `pytest_plugins` (a second conftest shadowed the root one). Open: adjacency = consecutive seat numbers (unmarked aisles not detected); explored seats can be taken before commit (re-checked on the page, fails without substitution); live-site seat URLs may not be reopenable directly (untested, explore phase only); options are not refreshed or expired; frontend does not use the split yet. |
| M7 | Done (awaiting review) | 683 passed, 0 skipped, 0 xfail; 95 unit/API + 4 browser tests; the 3 former M7 xfails pass | `selection/policy.py` is a small constraint solver. Every decision on a valid page is `selected`, `ask` (AMBIGUOUS, with numbered choices) or `unavailable` (reason names the constraint; nothing substituted); page problems are `not_evaluated` (`SelectionDecision.outcome`). Rules: a named theatre/time/seat is binding by default (was soft, which let a sold-out 7:30 PM silently become 10:15 PM); a softened one ("prefer X") narrows when met and asks when not, never picks. New hard limits `earliest_time`/`latest_time`/`max_price` (request, API with validation, saved state; old checkpoints still load). Theatres are judged from their shows, so a time/window/price narrows the theatre too. Showtimes/theatres are never picked by rank alone. Seats: N side by side in one row, never split; with several blocks: cheapest category, then nearest the row middle, then first row. Movies: one exact title, else one title containing the name; two matches ask (was: shortest title). Steps: ask -> `needs_input` (job AWAITING_INPUT with `choices`); the answer (number or name) is applied when the step reruns; a chosen theatre narrows `choose_show`. Unavailable -> failure marked `unavailable`, skipped by the retry/LLM-recovery loop. Bug found by the tests: a bare out-of-range number in an answer ("3") matched the "3" in "07:30 PM"; numbers are now only choice numbers. Open: the default seat rule (cheapest first) may pick front rows on a real map; prices on the listing are often "from" prices, so the limit is only reliable at the seat stage; adjacency = consecutive numbers (unmarked aisles not detected); commit (exact seats) does not re-apply `max_price` (the user chose them); movie-answer resume relies on rerunning the search (live site untested); frontend does not show questions/choices yet (M13). |
| M8 | Done (awaiting review) | 758 passed, 0 skipped, 0 xfail; 74 new tests in tests/llm; 8 of 8 planted bugs caught | `app/llm` is the only code that imports `openai` (checked by a test). Gemini primary plus Groq fallback, chosen by `LLM_*` settings, both OpenAI-compatible. Replies are validated against the pydantic schema with one repair request. Retries with backoff cover 429, 5xx and network errors; auth, 404 and bad requests are not retried. Contact details are redacted from prompts. Budget is per job run (calls and tokens); when it is spent or anything fails, callers fall back to their rules. Tests blank keys in conftest and use a mocked HTTP transport. Open items: (1) the budget resets when a job resumes (answer or restart), so it is per run, not per job lifetime; (2) live smoke test passed (`scripts/llm_smoke_test.py`: Gemini `gemini-2.5-flash` and Groq `openai/gpt-oss-120b`; `gemini-3.8-flash` is not served on the free key); (3) `OPENAI_*` settings were removed, so an old `.env` needs the new names. |
| M9 | Done (awaiting review) | 860 passed, 0 skipped, 0 xfail; 106 new tests in tests/understanding (43-phrasing table, ambiguity/invalid tables, conversations, LLM path, API); 9 of 9 planted bugs caught | `app/understanding/` replaces `planner/llm_extractor.py`. A `TaskDraft` holds slots that are known, ambiguous (choices), invalid (reason) or missing; required: movie, city, date, ticket count. Nothing is defaulted: no count, date or city is assumed (the old parser defaulted to 1 ticket and today). One question at a time, required slots first, then ambiguous optional ones; answers by number ("2", "the first one") or words; a bare pick is not also read as a count; a later value wins (corrections). Rules: relative dates (today/tonight/tomorrow/day after/in N days/this, next, bare weekday/this, next weekend/the 28th/25 Dec/Jan 2/31-12/ISO), past and impossible dates flagged; counts in digits and words, couple, me and my wife, 1-10 only; typo and shorthand fixes (tmrw, tix, Chenai, Banglore); times (at/around/after/before/between, 24 h, am/pm asked when missing unless tonight/evening/morning says it); time-of-day words become a hard window (evening 5-9 PM, tonight after 5 PM); price limit; theatre with soft "prefer"; seat class/position; a city inside a title (Chennai Express) is not the city. LLM path: the LLM finds slots with the user's exact quote; code drops any value whose quote is not in the message (no hallucinated defaults), computes dates and times from the quote itself, and fills gaps from the rules; any LLM error falls back to the rules. API: new stateless `POST /api/bookings/understand` (message + previous draft + expected slot -> question or a ready explore request); `/parse-prompt` now returns `status`, `question`, `draft` and `booking_input` only when complete (the 429/503 paths are gone: failures fall back). New `time_hardness`/`theatre_hardness` request fields reach the workflow. Live check (`scripts/understand_live_check.py`, Gemini 2.5 Flash, 6 calls, ~6.2k tokens): all messages read by the LLM, typos fixed (intersteller -> Interstellar), 'christmas eve' read where the rules cannot. It found 4 bugs, now fixed with regression tests: LLM listed guessed times for 'evening' (LLM time ambiguities are now ignored; times come from the user's words only); LLM dropped a reading of 'next weekend' (date ambiguities are now read by code from the quote); the rule alias eve->evening turned 'christmas eve' into a 5-9 PM window (alias removed); a number that is not one of the offered choices was read as a ticket count (now the question is asked again). Rerun live (4 conversations, 10 messages, 13 calls, ~10.7k tokens, all via the LLM): all 4 fixes confirmed; it found one more bug, now fixed with a test: answering '9 AM or 9 PM?' with '9 pm' turned 'around 9' into a binding time (it now stays soft). Open: the frontend reads `booking_input` without checking `status`, so an incomplete prompt breaks the form until M13; conversation state lives in the client until M12; rule-based titles end at words like "in"/"at" ("Love in Paris" needs quotes or the LLM); unknown cities are only taken as a bare answer to the city question. |
| M10 | Done (awaiting review) | 916 passed, 0 skipped, 0 xfail; 56 new tests in tests/plugins (manifest checks, 10-phrase routing table, unknown/ambiguous, LLM routing, price check end to end on its fixture shop, a test-only plugin through the unchanged core); 9 of 9 planted bugs caught | `PluginManifest` (`app/plugins/interfaces/manifest.py`): name, description, version, input model (JSON schema), workflows with their irreversible steps, a default workflow, keywords, examples, `build_input`. The loader refuses a plugin without a valid manifest: declared irreversible steps must equal the steps flagged `irreversible` (a manifest cannot hide a payment step), every workflow must be listed, the default workflow must be read-only. Router (`app/routing/`): the LLM picks from the closed list of installed names (or none); a name outside the list falls back to keywords; keywords decide without an LLM; outcomes routed / ambiguous (asks which) / unsupported ("I can't do that yet" plus what is possible). Generic core: `app/api/plugin_runtime.py` holds the plugin manager and the one browser executor for every plugin (BookMyShow's `_execute_in_browser` is now this executor; its request mapping moved into the plugin: `models/request_fields.py`, `manifest.py`); `app/api/endpoints/tasks.py`: `GET /api/plugins` (manifests; the 3 hard-coded mock plugins and the +3 in dashboard stats are gone), `POST /api/tasks/route`, `POST /api/tasks` (validates against the plugin's own input model, starts its read-only default workflow, always dry run), `GET /api/tasks/{id}`. A test checks these core files name no plugin. Second plugin `pricecheck`: product, optional price limit and in-stock filter; lookup_workflow (open store, search, read results; no irreversible step); results cheapest first, with a summary that says why nothing matched; store URL from `PRICECHECK_STORE_URL` (empty = not configured: the task fails with that message). Own fixture shop `tests/fixture_shop/` (made-up catalogue). Bug found by the tests: price labels like 'Rs. 349' were read as 0.349. Open: routing is per message, with no plugin-specific understanding yet (BookMyShow has M9's `/understand`; pricecheck input comes as JSON) - M12 joins route + understand into one conversation; live routing check (`scripts/route_live_check.py`, Gemini, 6 requests): 6 of 6 right, none fell back; keywords alone got only 1 of the 4 routable requests (they missed 'playing', 'go for', 'available'), so the keyword fallback is a safety net, not a substitute; keywords then added (playing, screenings, theatres, 'seats available' / available, in stock, deals, 'goes for' ...) with 7 more routing-table rows, now 3 of those 4 route without the LLM ('go for' left out: it would tie with 'let's go for a movie'); tasks via `/api/tasks` can only run read-only default workflows (commit still goes through the BookMyShow endpoints and approval); pricecheck has no real store configured, it is a proof of the abstraction; frontend does not use the task API yet (M13). |
| M11 | Done (awaiting review) | 957 passed, 0 skipped, 0 xfail; 51 new tests in tests/recovery + 3 in tests/llm (connection closed per call, images only to vision models) (renamed button, two popups and a 'Pay now' trap on the fixture shop through the task API; safety table, refusals, caps, verification, cache, screenshots); 13 of 13 planted bugs caught | `app/recovery/` (plugin-agnostic) replaces `agent/llm_monitor.py`, which could click any text the LLM named and accepted a 'retry' as recovery. When a step fails: (1) saved repairs for this site and step are replayed, with no LLM call; (2) a rule closes a popup with an obvious dismiss button, with no LLM call; (3) a ReAct loop: observe (numbered interactive elements, open dialogs, text excerpt, a JPEG screenshot for vision models: Gemini yes, Groq no), the LLM picks ONE action from click / type / scroll / close_popup / wait / give_up, code checks and applies it. Code, not the LLM, confirms a repair: the step's `goal_reached` turns True (and was not True before), or the step passes when rerun. Only confirmed repairs are cached (`recovery_fixes` table, per site + plugin + step, max 3, a stale one is deleted when it fails). Safety: never on irreversible steps (refused before the page is touched, also in the engine itself), unavailable or unrecoverable failures, or non-web pages; refuses controls that look like pay/checkout/order/confirm/proceed/login, links off the site or to such paths, password/card/OTP fields, disabled elements; 'type' only enters a value the step names (the agent gives the name, e.g. 'product', never text), and the cache stores the name, not the value; a field's contents are never shown or matched; page text is labelled untrusted data. Caps: `RECOVERY_MAX_TURNS` (4) per step, `RECOVERY_MAX_STEPS` (3) per run (0 = off), the job's LLM budget. Steps gained `goal`, `recovery_goal()` (description + typable values) and `goal_reached()`; BookMyShow steps return None (they record state while running, so only a rerun confirms). LLM layer: `complete_json(..., images=)`, sent only to vision presets. `Locator.click(timeout=)`. Both workflows report `recoveries` in their result. Bugs found: field values were used as element text (a cached repair would never match again, and typed values reached the prompt); the orchestrator's failure screenshot imported a missing `ImageType`, so it never saved one (fixed). Changed behaviour: an unexpected (non-LLM) error inside recovery now fails the job instead of being swallowed. Live check (`scripts/recovery_live_check.py`, Gemini 2.5 Flash with screenshots, local fixture shop only): first run: the 5 results seen were OK (the 6th was cut off in the output), and it found 2 problems, both fixed: the model typed the text 'kettle' instead of the value name 'product' (refused, it corrected itself; the prompt now says to give the name before the colon), and every job left an LLM connection pool open ('Event loop is closed' warnings; the OpenAI-compatible client now opens and closes one connection per call, which also covers the router and the request reader). Rerun: renamed button, unusual popup and 'Pay now' trap each repaired by the LLM on run 1 (2, 1 and 2 calls, ~9.5k tokens in all) and from the cache on run 2 with 0 LLM calls; 'Pay now' never clicked; 0 problems, no warnings. Open: BookMyShow recovery is tested with stub steps, not a popup on the BookMyShow fixture site; a duplicated element (two identical buttons) is refused rather than disambiguated; cached repairs never expire by age; the screenshot may show page content to the model (recovery never runs on the contact/payment steps); full suite now ~5 min locally (recovery tests ~45 s). |
| M12 | Done (awaiting review) | 1021 passed, 0 skipped, 0 xfail; 64 new tests in tests/conversation (the whole conversation ask -> answer -> options -> choose -> approve -> done through HTTP with a scripted executor; every job state for both jobs; routing outcomes; a job that asks; cancel at every stage; bad choices; races; the SSE stream; plus a real-browser conversation on the BookMyShow fixture site (dry-run commit, stops at contact details) and on the price-check fixture shop); 16 of 16 planted bugs caught (2 missed at first, tests added) | `app/conversation/`: a conversation ("task") is a database row (`conversation_tasks`: plugin, the plugin's draft, the open question, the transcript, the explore job id and at most one commit job id). Its stage is never stored: `stage_of` works it out from the row and its current job, so it cannot drift from the job machine. Stages: CLARIFYING, EXPLORING, AWAITING_INPUT, CHOOSING, COMMITTING, AWAITING_APPROVAL, DONE, FAILED, CANCELLED, UNSUPPORTED; every view lists the allowed `actions`. Writes use optimistic locking (a version per row), so two racing answers or choices cannot both win and a conversation never starts two commit jobs. Generic core: plugins opt in through `ConversationSpec` in their manifest (`understand`, `options`, `commit_workflow`, `build_commit_input`); the loader checks the hooks (commit workflow declared, not the default, both or neither). BookMyShow uses M9's Understander and M6's `validate_choice` (the option always comes from the stored explore result; `/api/bookings/{id}/commit` now shares this code); pricecheck got a small rule reader (product, 'under N rupees', 'in stock'; asks 'Which product?' when none). API on `/api/tasks`: `POST` (a message: routed, then clarified; or plugin + input as in M10; plugin + message skips routing), `GET /{id}`, `POST /{id}/answer` (the clarifying question, a plugin pick by number or words, or a running job's question), `/choose` (option_id + exact choice, dry run by default), `/approve` (commit job only; a dry run is refused), `/cancel` (a waiting job is cancelled, a running job stops at its next step boundary), `GET /{id}/stream` (SSE: `step` events of both jobs, `task` events when the view changes; ends when the user is needed or the task is final; 10-minute cap, the client reconnects). Changed: `POST /api/tasks` returns the task view; its `request_id` is the task's id, the job's is `explore_job_id` (one M10 test updated). Open: the frontend still uses `/api/bookings` (M13); the old one-shot and explore/commit booking endpoints stay until then; pricecheck's reader is rules only (no LLM path); an impossible request (earliest after latest) is a 422 and the question stays open rather than a new question; stream step events come from the in-memory event bus (lost on restart, task events are not); no live LLM check was run for M12 (routing and understanding are unchanged from M9/M10). |
| M13 | Not started | | |
| M14 | Not started | | |
| M15 | Not started | | |
| M16 | Not started | | |
| M17 | Not started | | |

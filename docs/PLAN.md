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
- **Build:** one `LLMClient` interface (structured output into pydantic models, timeouts, retries, token and cost counting); an OpenAI implementation; a fake client for tests; per-job LLM budget.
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
| M6 | Done (awaiting review) | 581 passed, 0 skipped, 3 xfail (M7 only); 35 unit/API + 8 browser tests | `explore_workflow` (read-only: homepage → city → movie → date → `collect_options`) lists every show for the date (theatre, time, availability, price only if shown, `matches_request`) with a stable `option_id`, and opens up to `max_seat_maps` (default 3, max 10) seat maps, matching shows first: categories, prices, free seats, runs of adjacent free seats. It never clicks a seat and has no irreversible step. `commit_workflow` (`open_chosen_show` → `choose_seats` → skip food → contact → verify) starts from ONE explored option: opens its seat URL directly, refuses a page showing another theatre/time/date, selects exactly the chosen seats (`select_named_seats`: no substitution) and stays behind the safety gate. API: `POST /api/bookings/explore`, `GET /{id}/options`, `POST /{id}/commit` (`option_id` + exact `seats`; the option is taken from the stored explore result, never from the request body; 409 if the explore is not completed, 422 if the option/seats cannot be committed). The one-shot `POST /api/bookings/` stays until the frontend moves (M13). Executor runs `job.workflow`. Fixes: `verify_booking` clicks Continue/Pay but was not irreversible (a restart during it would have re-run it): now gated; `CheckoutPage.fill_contact_details` spliced email/phone into JS (an apostrophe broke it) and logged them: now passed as a script argument, not logged. Shared e2e fixtures in `tests/e2e/fixtures.py` via root `pytest_plugins` (a second conftest shadowed the root one). Open: adjacency = consecutive seat numbers (unmarked aisles not detected); explored seats can be taken before commit (re-checked on the page, fails without substitution); live-site seat URLs may not be reopenable directly (untested, explore phase only); options are not refreshed or expired; frontend does not use the split yet. |
| M7 | Not started | | |
| M8 | Not started | | |
| M9 | Not started | | |
| M10 | Not started | | |
| M11 | Not started | | |
| M12 | Not started | | |
| M13 | Not started | | |
| M14 | Not started | | |
| M15 | Not started | | |
| M16 | Not started | | |
| M17 | Not started | | |

# Security (M16)

Who this is for: whoever runs an AgentForge server or reviews a change to it.
It covers who can use the API, what each user can see, what is never stored,
and what is still open.

## Summary

| Area | What is in place | Proven by |
|---|---|---|
| Sign-in | Every `/api` route except sign-in needs a user's access token | `tests/security/test_auth.py` (every route, generated from the app's own route list, refuses a request without one) |
| Ownership | A task and its jobs belong to the user who started them; anyone else gets 404 | `tests/security/test_isolation.py` |
| Rate limits | Per user: all requests, and a tighter limit on requests that start a job or call the LLM; per address: sign-in attempts | `tests/security/test_rate_limits.py` |
| Secrets | Read only from the environment (`backend/.env` or real environment variables) through `app/core/config.py`; masked in logs and in job traces | `tests/security/test_secrets.py` |
| Payment data | Card numbers, CVVs, PINs and OTPs are refused before anything stores them | `tests/security/test_payment_data.py` |
| Site logins | Not needed, so no store for them was built (see below) | — |
| Terms of use | **Not reviewed yet** (see below) | — |

## Sign-in

- **Users and tokens.** A user is a name and one access token, created from the command line. The token is shown once; only its SHA-256 hash is stored, so a copy of the database lets nobody sign in. The API has no way to create a user.

  ```bash
  cd backend
  python -m app.cli users add asha         # prints the token once
  python -m app.cli users list             # names only, never tokens
  python -m app.cli users new-token asha   # replaces the token; the old one stops working
  python -m app.cli users disable asha     # the token stops working; tasks are kept
  python -m app.cli users enable asha
  ```

- **Scripts** send `Authorization: Bearer <token>`.
- **The web app** asks for the token once and exchanges it at `POST /api/auth/login` for a cookie. The cookie has these properties:
  - `HttpOnly`: page scripts cannot read it.
  - `SameSite=Strict`, with path `/api`.
  - `Secure` when `ENVIRONMENT=production`.
  - It lasts `SESSION_COOKIE_DAYS` (7) days.

  The cookie is what lets the progress stream (`EventSource`) and screenshots (`<img>`) authenticate, since neither can send a header. A request that changes something with the cookie must also carry the `X-AgentForge-Client` header. Another site's page cannot add that header without passing CORS, which blocks cross-site request forgery.
- **Failures.** A wrong, missing or disabled token gets 401 with `WWW-Authenticate: Bearer`, and the web app goes back to its sign-in form.
- **Public routes.** `/health`, `/` and sign-in/sign-out need no user. The API description (`/api/docs`, `/api/openapi.json`) is switched off in production.
- **Removed.** `GET /api/executions` and `GET /api/dashboard/stats` listed every user's runs and nothing used them, so they are gone.

## Ownership

- **Where it is enforced.** The conversation service (`app/conversation/service.py`) is built per request with the signed-in user's id. Its `require()` is the one place a task is looked up, and it treats another user's task as not found.
- **Routes covered.** Every task route goes through it: read, stream, trace, screenshots, answer, choose, approve and cancel. A screenshot is served only for a job of that task.
- **Nothing leaks to another user.** Ben gets 404 for each of those routes on Asha's task, Asha's commit is still waiting for her approval afterwards, and `GET /api/metrics` counts only the caller's own jobs.
- **Saved preferences (M18)** are stored per user and plugin (`user_preferences`) and read and written only with the signed-in user's id: through `/api/preferences` and "remember ..." messages. One user's preferences never fill another user's request, and the preferences API refuses payment details like every other route.
- **Watches and notifications (M19)** belong to the user who asked. A watch's checks and the explore it starts run as that user's jobs; `/api/notifications` lists and marks only the caller's own (another user's id is a 404). A watch only ever runs the plugin's read-only default workflow as a dry run, so it can never choose seats or book. Each user has at most `WATCH_MAX_PER_USER` (5) active watches, checks are at least 15 minutes apart (`WATCH_INTERVAL_SECONDS`, default 30) and at most `WATCH_MAX_CHECKS_AT_ONCE` (1) runs at a time, so watching cannot hammer the site. Notifications stay in the app's database: no email, push service or webhook.
- **Tasks from before M16** have no owner and are shown to nobody.
- **Existing databases.** The new `owner` columns are added in place on start-up (`app/database/columns.py`, `ALTER TABLE ... ADD COLUMN`), for SQLite and Postgres alike.

## Rate limits

| Setting | Default | Counts |
|---|---|---|
| `RATE_LIMIT_PER_MINUTE` | 120 | every API request, per user |
| `RATE_LIMIT_TASKS_PER_MINUTE` | 10 | starting a task, routing, answering, choosing, approving (they can start a browser or call the LLM), per user |
| `RATE_LIMIT_SIGNIN_PER_MINUTE` | 10 | sign-in attempts, per client address, right or wrong |
| `STREAMS_PER_USER` | 5 | progress streams open at once, per user (each can last 10 minutes) |

- Over a limit, the API answers 429 with `Retry-After`.
- A refused request is not counted, so a client that waits gets through.
- A value of 0 turns a limit off.
- The counts live in the API process, which is fine while there is one process. They move to Redis with the worker in M17.

## Secrets

- **Where they live.** Settings are read only from the environment and `backend/.env`, which git ignores. A test checks that no module reads `.env` or `os.environ` itself.
- **No defaults.** No secret setting has a default value.
- **Nothing committed.** No tracked file contains anything shaped like a Gemini, Groq, OpenRouter or OpenAI key; a test checks this.
- **Removed settings.** The unused `JWT_SECRET_KEY`, `JWT_ALGORITHM` and `ACCESS_TOKEN_EXPIRE_MINUTES` are gone, along with the `python-jose` and `passlib` dependencies (never imported). Opaque hashed tokens need no signing key.
- **Redaction (`app/core/redact.py`)** runs on every log record (console and JSON file, message and traceback), and on every job error and trace message before it is saved. It masks:
  - the values of the secret settings: names with a `KEY`, `SECRET`, `TOKEN` or `PASSWORD` part, and the password in `DATABASE_URL`;
  - anything shaped like a credential: `Bearer …`, `af_…` access tokens, provider keys, `?key=…` in URLs, and `user:password@` in URLs.

  Tracebacks never print variable values (M14).

## Payment data

- **The agent never pays.** A booking stops at the site's own payment page and the user pays there, by UPI app or QR. So AgentForge never needs a card number, CVV, UPI PIN or OTP.
- **The check (`app/core/payment_data.py`).** It covers every message, answer, plugin input and seat choice before the request touches the database, the logs or an LLM, and refuses the request with 422 and an explanation. It looks for:
  - card numbers: 13–19 digits passing the Luhn check (phone numbers never match);
  - a CVV, PIN, MPIN or OTP word followed by digits.

  Tests show that nothing was stored after a refused request.
- **What is stored, and isn't payment data.** The contact details a real booking needs (email and phone) are stored with the job, and they can appear in its screenshots. Screenshots are deleted 7 days after the job ends (`JOB_SCREENSHOTS_KEEP_DAYS`).

## Site logins

Not needed. BookMyShow's checkout takes contact details, not an account, and the price-check plugin only reads a store's pages. Nothing logs in to a site, so no credential store was built. If a plugin ever needs a login, the credential must go in an encrypted store, never in job input or the database in plain text. That is a requirement for that plugin's milestone.

## Terms of use: not reviewed yet

I couldn't read BookMyShow's terms or its `robots.txt`: the site refuses automated fetches from this environment. Before any live run, someone needs to read these in a browser:

- **terms of use:** whether they allow automated access, bots or scripts, and booking on someone else's behalf;
- **robots.txt:** whether the paths the plugin uses are allowed (search, movie pages, `buytickets`, seat layout).

Record the date and the relevant clauses here.

Until then:
- **BookMyShow:** use the plugin only against the local fixture site (`BOOKMYSHOW_BASE_URL`), as every test does. A live run, even explore-only, should wait for this review.
- **Price check:** the store is not set by default (`PRICECHECK_STORE_URL` is empty). Any store configured later needs the same review.

## Review checklist

| Check | Result |
|---|---|
| Unauthenticated request to any `/api` route | 401 (test runs over every route) |
| User A reads, streams, answers, chooses, approves or cancels user B's task | 404, and B's task is unchanged |
| Metrics show other users' jobs | No |
| Token stored in plain text | No (SHA-256 hash) |
| Token or provider key in the console or JSON log | No (test runs real requests and logs fake keys) |
| Secret in a stored job error or trace | No (masked on write) |
| Card number, CVV or OTP accepted and stored | No (422, nothing stored) |
| Cookie readable by page scripts or sent cross-site | No (`HttpOnly`, `SameSite=Strict`) |
| Cross-site POST with the cookie | 403 without the client header; CORS allows only the configured origins and headers, and the app refuses to start with `CORS_ORIGINS` set to `*` |
| Guessing tokens | 10 attempts a minute per address, then 429 |
| API description in production | Off |

## Still open

- **No HTTPS in this repo.** Production must sit behind TLS (M17), or the cookie and Bearer tokens travel in clear text.
- **Tokens don't expire on their own.** Replace one with `users new-token`, or stop it with `users disable`. There are no roles: every user has the same rights over their own tasks, and the CLI is the only admin tool.
- **Per-process limits.** Rate limits are counted per process (M17 moves them to Redis), and there is no limit on how many jobs one user runs at once beyond the per-minute limit.
- **No audit log.** Sign-ins and refused requests are not recorded anywhere but the normal log.
- **The LLM sees user text.** What users type still goes to the configured LLM provider (free tiers may keep it). Payment details are refused first, but contact details in a request would be sent.

# Deploying AgentForge (M17)

## What runs

| Service | Image | Does |
|---|---|---|
| `web` | `frontend/Dockerfile` (Caddy) | Serves the app, forwards `/api` and `/health` to `api`, and gets HTTPS certificates. **The only published port.** |
| `api` | `backend/Dockerfile` | Runs the migrations, then serves the API. Records jobs; never runs them (`JOBS_RUNNER=worker`). |
| `worker` | the same backend image | Runs queued jobs with headless Chromium (`python -m app.cli worker`). |
| `db` | `postgres:16-alpine` | All state: users, tasks, jobs and their checkpoints, the worker's heartbeat. |

**There is no Redis.** The PLAN suggested Redis and a worker library. Instead the jobs table is the queue:
- The worker picks up QUEUED jobs, and the runner claims each one by moving it to RUNNING under a row lock.
- A job that is waiting, answered or approved is already stored with the state that says what happens next.
- With a single source of truth, nothing is lost when the queue restarts.

### The worker

- **Run one worker.** It runs up to `WORKER_CONCURRENCY` jobs at once, each with its own browser. A second worker refuses to start while the first one's heartbeat is fresh, because on start-up a worker takes over every job left RUNNING.
- **Stopping** (`docker compose stop`, a deploy):
  - running jobs get 20 s to finish or reach a wait
  - jobs still running after that are stopped, and the next start resumes each from its last checkpoint
  - a job stopped inside an irreversible step is marked FAILED and not re-run, because the step may have taken effect
- **Crashing:** the container restarts and the same recovery runs.
- **Readiness:** `GET /health/ready` returns 503 until a worker has sent a heartbeat in the last 30 s.

### Migrations

- `python -m app.cli migrate` (Alembic, `backend/migrations/`) creates and upgrades the schema. The `api` container runs it before starting.
- The first migration also takes over a database the app made before M17: it adds only what's missing.
- A schema change needs a new migration file. `tests/deploy/test_migrations.py` fails if the migrations and the models disagree.

## Running it on one machine

```bash
cp .env.example .env            # set POSTGRES_PASSWORD (letters and digits)
docker compose up -d --build --wait
docker compose exec api python -m app.cli users add <name>    # prints the token once
```

Open http://localhost:8080 and sign in with the token.

## Deploying to a server

**One-time setup on the server** (any Linux VM with Docker and the compose plugin):
1. Point a DNS name at the server. Open ports 80 and 443.
2. Create a folder, for example `/srv/agentforge`, holding a `.env` built from `.env.example`. Set:
   - `POSTGRES_PASSWORD`
   - `SITE_ADDRESS=<the DNS name>`
   - `HTTP_PORT=80`
   - `HTTPS_PORT=443`
   - the LLM keys, if you use them

   Caddy obtains the certificate itself.
3. Let Docker pull the private images: run `docker login ghcr.io` with a GitHub token that has `read:packages`.

**One-time setup on GitHub** (Settings → Secrets and variables → Actions):
- **Repository variable** `DEPLOY_HOST`: the server's name. Without it, releases skip the deploy job.
- **Environment `production`:**
  - variables `DEPLOY_USER`, `DEPLOY_PATH` (e.g. `/srv/agentforge`) and `DEPLOY_URL` (e.g. `https://agentforge.example.com`)
  - secret `DEPLOY_SSH_KEY`: a key that only this deploy uses
  - secret `DEPLOY_KNOWN_HOSTS`: the output of `ssh-keyscan <server>`, so the host key is pinned
  - secret `SMOKE_TOKEN`: create the user on the server after the first deploy with `docker compose exec api python -m app.cli users add smoke`

**Releasing:** push a tag, for example `git tag v1.0.0 && git push origin v1.0.0`. The workflow `.github/workflows/release.yml` then:
1. runs the full CI
2. builds both images, starts the whole stack in the runner (throwaway password, no LLM keys), creates a user and runs the smoke test
3. restarts the worker and runs the smoke test again
4. pushes `ghcr.io/<owner>/agentforge-backend:<tag>` and `ghcr.io/<owner>/agentforge-web:<tag>`
5. copies `docker-compose.yml` to the server, pulls the images and starts them, then runs the smoke test against `DEPLOY_URL`

**Rolling back:** on the server, run:

```bash
AGENTFORGE_IMAGE_PREFIX=ghcr.io/<owner>/agentforge AGENTFORGE_TAG=<older tag> docker compose up -d --no-build --wait
```

Migrations only add things, so an older image runs on a newer schema. A migration that removes or renames something must say so in its file.

**Backups:**

```bash
docker compose exec -T db pg_dump -U agentforge agentforge > backup.sql
```

Run it daily, for example from cron, and keep the copies off the server. The `screenshots` volume is disposable: screenshots are deleted after `JOB_SCREENSHOTS_KEEP_DAYS` anyway.

## The smoke test

```bash
AGENTFORGE_TOKEN=<token> python backend/scripts/smoke_test.py https://agentforge.example.com
```

It changes nothing. It checks:
- health and readiness, which require both the database and the worker
- the app page and its security headers
- that the API refuses requests with no token and accepts the given one
- that plugins and metrics answer
- that the API docs are hidden in production

The token is read from the environment and never printed.

`--task "<message>"` also starts a task and waits for the worker to run its first job. That job is an explore job: a dry run that never books or pays, but it does open the real site. Releases never use `--task`.

## Not verified yet

- The images have not been built on the development machine, which has no Docker. The first tagged release is their first build, and `tests/deploy/test_deploy_files.py` only reads the files.
- No server is configured, so the deploy job hasn't run.
- No Content-Security-Policy header yet: it needs checking in a real browser against the built app.

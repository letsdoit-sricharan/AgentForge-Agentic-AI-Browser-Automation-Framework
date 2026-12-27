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

- **Run one worker.** It runs up to `WORKER_CONCURRENCY` jobs at once, each with its own browser. A second worker refuses to start while the first one's heartbeat is fresh, because on start-up a worker takes over every job left RUNNING. The worker also runs the watches (M19): each poll it queues the checks that are due (`WATCH_*` settings in `backend/app/core/config.py`).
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

Set the server up once by hand, then every tag deploys to it. The server is started by hand first because the deploy job ends with a smoke test, and that test needs the token of a user that only exists once the stack is running.

**What you need**
- A Linux VM, **x86_64** (the images are built for amd64 only, so ARM machines such as Oracle's free Ampere won't run them), with **2 GB of memory or more** (4 GB is comfortable). Ubuntu 24.04 is what the setup script expects.
- A DNS name pointing at it. A free option that needs no account: the server's IP through sslip.io, e.g. `203-0-113-7.sslip.io`. Caddy gets a Let's Encrypt certificate for it.
- Ports 22, 80 and 443 open in the cloud provider's firewall.

**1. Make a deploy key** on your own machine. It is used only by the deploy job:

```bash
ssh-keygen -t ed25519 -f agentforge_deploy -N "" -C agentforge-deploy
```

**2. Run the setup script on the server.** Copy it, the compose file and the public key across, then run it as root:

```bash
scp deploy/setup_server.sh docker-compose.yml agentforge_deploy.pub root@<server>:
ssh root@<server> "bash setup_server.sh --domain <dns name> --ssh-key agentforge_deploy.pub"
```

`deploy/setup_server.sh`:
- refuses a non-x86_64 server and warns below 2 GB of memory or when the name does not resolve yet
- installs Docker if it is missing
- creates the user `deploy` (in the `docker` group) and installs the public key for it
- creates `/srv/agentforge` and writes its `.env` (mode 600) with a generated `POSTGRES_PASSWORD`, `SITE_ADDRESS=<dns name>`, ports 80/443 and `ENVIRONMENT=production`
- pulls the published images (default tag `v0.17.0-rc2`; `--tag` picks another) and starts the stack
- creates the user `smoke` and prints its token once
- prints the GitHub values below, including the server's host keys for `DEPLOY_KNOWN_HOSTS`

Running it again keeps the existing user, key, `.env` and smoke user. `--help` lists the options. If the pull fails because the GitHub packages are private, sign in once as the deploy user with a token that has `read:packages` (`sudo -u deploy -H docker login ghcr.io -u <GitHub user>`) and run the script again.

The script never asks for LLM keys. To use the free hosted LLMs, uncomment the `LLM_` lines in `/srv/agentforge/.env` on the server and fill them in. They are picked up at the next deploy.

**3. Check it** by opening `https://<dns name>`. Create your own user with `cd /srv/agentforge && docker compose exec api python -m app.cli users add <name>`.

**4. One-time setup on GitHub** (Settings → Secrets and variables → Actions). The script prints these values:
- **Repository variable** `DEPLOY_HOST`: the DNS name. Without it, releases skip the deploy job.
- **Environment `production`:**
  - variables `DEPLOY_USER` (`deploy`), `DEPLOY_PATH` (`/srv/agentforge`) and `DEPLOY_URL` (`https://<dns name>`)
  - secret `DEPLOY_SSH_KEY`: the contents of the private key file `agentforge_deploy` (not the `.pub`)
  - secret `DEPLOY_KNOWN_HOSTS`: the host-key lines the script printed, so the host key is pinned
  - secret `SMOKE_TOKEN`: the smoke user's token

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

- The images are built and run only in GitHub's runner (release `v0.17.0-rc2` passed the stack smoke test and published them). The development machine has no Docker, and `tests/deploy/test_deploy_files.py` only reads the files.
- No server is configured, so the deploy job hasn't run. `deploy/setup_server.sh` has only been checked for syntax and argument handling; it hasn't run on a real server yet.
- No Content-Security-Policy header yet: it needs checking in a real browser against the built app.

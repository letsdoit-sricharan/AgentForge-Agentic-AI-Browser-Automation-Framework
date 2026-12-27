#!/usr/bin/env bash
# One-time setup of an AgentForge server. See docs/DEPLOY.md, "Deploying to a
# server".
#
# Run it as root on a fresh x86_64 Ubuntu VM:
#
#   sudo bash setup_server.sh --domain agentforge.example.com --ssh-key agentforge_deploy.pub
#
# It installs Docker, creates the deploy user and /srv/agentforge, writes the
# .env (with a generated database password), starts the published images and
# creates the "smoke" user. At the end it prints the values for GitHub.
#
# Running it again is safe: an existing user, key, .env and smoke user are kept.
# It never asks for LLM keys: add those to the .env on the server afterwards.

set -euo pipefail

DOMAIN=""
SSH_KEY=""
TAG="v0.17.0-rc2"
REPO="letsdoit-sricharan/AgentForge-Agentic-AI-Browser-Automation-Framework"
DEPLOY_USER="deploy"
DEPLOY_PATH="/srv/agentforge"
COMPOSE_SOURCE=""
START=1
SMOKE_USER="smoke"

usage() {
    cat <<EOF
Usage: sudo bash setup_server.sh --domain NAME [options]

  --domain NAME     DNS name that points at this server (required)
  --ssh-key KEY     deploy public key: a .pub file or the key text
  --tag TAG         image tag to start first (default: $TAG)
  --repo OWNER/NAME GitHub repository (default: $REPO)
  --user NAME       deploy user (default: $DEPLOY_USER)
  --path DIR        install folder (default: $DEPLOY_PATH)
  --compose FILE    docker-compose.yml to use (default: the one next to this
                    script, else downloaded from the repository at --tag)
  --no-start        set everything up but do not start the stack
EOF
}

say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mWARNING: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --domain)   DOMAIN="${2:-}"; shift 2 ;;
        --ssh-key)  SSH_KEY="${2:-}"; shift 2 ;;
        --tag)      TAG="${2:-}"; shift 2 ;;
        --repo)     REPO="${2:-}"; shift 2 ;;
        --user)     DEPLOY_USER="${2:-}"; shift 2 ;;
        --path)     DEPLOY_PATH="${2:-}"; shift 2 ;;
        --compose)  COMPOSE_SOURCE="${2:-}"; shift 2 ;;
        --no-start) START=0; shift ;;
        -h|--help)  usage; exit 0 ;;
        *)          usage >&2; die "unknown option: $1" ;;
    esac
done

# --- Checks -------------------------------------------------------------------
[[ -n "$DOMAIN" ]] || { usage >&2; die "--domain is required"; }
[[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$ ]] \
    || die "not a DNS name: $DOMAIN"
[[ "$TAG" =~ ^[A-Za-z0-9._-]+$ ]] || die "not an image tag: $TAG"
[[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "--repo must be OWNER/NAME"
[[ "$DEPLOY_USER" =~ ^[a-z_][a-z0-9_-]*$ ]] || die "not a user name: $DEPLOY_USER"
[[ "$DEPLOY_PATH" == /* ]] || die "--path must be absolute"
[[ $EUID -eq 0 ]] || die "run this as root (sudo bash $0 ...)"
[[ "$(uname -m)" == "x86_64" ]] \
    || die "this server is $(uname -m); the published images are built for x86_64 only"

OWNER="${REPO%%/*}"
PREFIX="ghcr.io/${OWNER,,}/agentforge"

mem_mb=$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)
if (( mem_mb < 1900 )); then
    warn "this server has ${mem_mb} MB of memory; Postgres, the API and Chromium need 2 GB or more"
fi

say "Checking that $DOMAIN points here"
resolved=$(getent ahostsv4 "$DOMAIN" | awk 'NR == 1 {print $1}' || true)
if [[ -z "$resolved" ]]; then
    warn "$DOMAIN does not resolve yet. Caddy cannot get a certificate until it points at this server."
elif ! hostname -I | tr ' ' '\n' | grep -qxF "$resolved"; then
    echo "$DOMAIN resolves to $resolved. That is not an address on this machine's interfaces,"
    echo "which is normal behind cloud NAT; make sure it is this server's public address."
else
    echo "$DOMAIN resolves to $resolved, an address of this server."
fi

# --- Docker -------------------------------------------------------------------
say "Docker"
if ! command -v docker >/dev/null 2>&1; then
    curl -fsSL https://get.docker.com | sh
fi
docker compose version >/dev/null 2>&1 || die "the Docker compose plugin is missing"
systemctl enable --now docker >/dev/null 2>&1 || true
docker --version

# --- Deploy user and SSH key --------------------------------------------------
say "Deploy user $DEPLOY_USER"
if ! id -u "$DEPLOY_USER" >/dev/null 2>&1; then
    adduser --disabled-password --gecos "" "$DEPLOY_USER"
fi
usermod -aG docker "$DEPLOY_USER"
DEPLOY_HOME=$(getent passwd "$DEPLOY_USER" | cut -d: -f6)

if [[ -n "$SSH_KEY" ]]; then
    if [[ -f "$SSH_KEY" ]]; then
        key=$(head -n 1 "$SSH_KEY" | tr -d '\r')
    else
        key=$(printf '%s' "$SSH_KEY" | tr -d '\r')
    fi
    [[ "$key" != *"PRIVATE KEY"* ]] \
        || die "that is a private key. Pass the .pub file; the private key goes into GitHub only."
    [[ "$key" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521))\ [A-Za-z0-9+/=]+ ]] \
        || die "--ssh-key is not an SSH public key"
    install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$DEPLOY_HOME/.ssh"
    auth="$DEPLOY_HOME/.ssh/authorized_keys"
    touch "$auth"
    grep -qxF "$key" "$auth" || printf '%s\n' "$key" >> "$auth"
    chown "$DEPLOY_USER:$DEPLOY_USER" "$auth"
    chmod 600 "$auth"
    echo "The deploy key can sign in as $DEPLOY_USER."
else
    warn "no --ssh-key given; add the deploy public key to $DEPLOY_HOME/.ssh/authorized_keys yourself"
fi

# --- Install folder and compose file ------------------------------------------
say "Install folder $DEPLOY_PATH"
# backend/ and frontend/ stay empty: compose names them as build contexts,
# but the server only pulls images.
install -d -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$DEPLOY_PATH" "$DEPLOY_PATH/backend" "$DEPLOY_PATH/frontend"

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [[ -z "$COMPOSE_SOURCE" ]]; then
    for candidate in "$script_dir/docker-compose.yml" "$script_dir/../docker-compose.yml"; do
        if [[ -f "$candidate" ]]; then COMPOSE_SOURCE="$candidate"; break; fi
    done
fi
if [[ -n "$COMPOSE_SOURCE" ]]; then
    [[ -f "$COMPOSE_SOURCE" ]] || die "no such file: $COMPOSE_SOURCE"
    install -m 644 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$COMPOSE_SOURCE" "$DEPLOY_PATH/docker-compose.yml"
    echo "Copied $COMPOSE_SOURCE."
else
    url="https://raw.githubusercontent.com/$REPO/$TAG/docker-compose.yml"
    tmp=$(mktemp)
    curl -fsSL "$url" -o "$tmp" || die "could not download $url"
    install -m 644 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$tmp" "$DEPLOY_PATH/docker-compose.yml"
    rm -f "$tmp"
    echo "Downloaded docker-compose.yml at $TAG."
fi

# --- .env ---------------------------------------------------------------------
say "Settings ($DEPLOY_PATH/.env)"
env_file="$DEPLOY_PATH/.env"
if [[ -f "$env_file" ]]; then
    echo "Keeping the existing .env."
    current=$(sed -n 's/^SITE_ADDRESS=//p' "$env_file" | tail -n 1)
    [[ "$current" == "$DOMAIN" ]] \
        || warn ".env has SITE_ADDRESS=$current, not $DOMAIN; edit it if the name changed"
else
    password=$(openssl rand -hex 24 2>/dev/null || od -An -tx1 -N24 /dev/urandom | tr -d ' \n')
    (
        umask 077
        cat > "$env_file" <<EOF
# Written by setup_server.sh. Stays on this server: never copy it into the repo.
POSTGRES_PASSWORD=$password
SITE_ADDRESS=$DOMAIN
HTTP_PORT=80
HTTPS_PORT=443
ENVIRONMENT=production
WORKER_CONCURRENCY=2
RATE_LIMIT_PER_MINUTE=120
RATE_LIMIT_TASKS_PER_MINUTE=10
RATE_LIMIT_SIGNIN_PER_MINUTE=10
LOG_LEVEL=INFO

# Optional: free hosted LLMs. Uncomment, fill in, then restart:
#   docker compose up -d --no-build   (with AGENTFORGE_IMAGE_PREFIX and AGENTFORGE_TAG set)
# LLM_PROVIDER=gemini
# LLM_API_KEY=
# LLM_MODEL=
# LLM_FALLBACK_PROVIDER=groq
# LLM_FALLBACK_API_KEY=
# LLM_FALLBACK_MODEL=
EOF
    )
    unset password
    echo "Wrote a new .env with a generated database password."
fi
chown "$DEPLOY_USER:$DEPLOY_USER" "$env_file"
chmod 600 "$env_file"

# --- Firewall -----------------------------------------------------------------
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    say "Firewall (ufw)"
    ufw allow 22/tcp >/dev/null && ufw allow 80/tcp >/dev/null && ufw allow 443/tcp >/dev/null
    echo "Opened ports 22, 80 and 443."
fi
echo "Also open ports 22, 80 and 443 in your cloud provider's firewall, if it has one."

# --- Start --------------------------------------------------------------------
dc() {
    sudo -u "$DEPLOY_USER" -H env AGENTFORGE_IMAGE_PREFIX="$PREFIX" AGENTFORGE_TAG="$TAG" \
        docker compose --project-directory "$DEPLOY_PATH" -f "$DEPLOY_PATH/docker-compose.yml" "$@"
}

if (( START )); then
    say "Pulling $PREFIX-backend:$TAG and $PREFIX-web:$TAG"
    if ! dc pull api worker web db; then
        echo
        echo "The pull failed. If the GitHub packages are private, sign in once as $DEPLOY_USER"
        echo "with a GitHub token that has read:packages, then run this script again:"
        echo "  sudo -u $DEPLOY_USER -H docker login ghcr.io -u <your GitHub user name>"
        exit 1
    fi

    say "Starting the stack"
    if ! dc up -d --no-build --wait --wait-timeout 300; then
        dc ps || true
        die "the stack did not become healthy; see: cd $DEPLOY_PATH && docker compose logs --tail 100"
    fi
    dc ps

    say "Smoke-test user \"$SMOKE_USER\""
    existing=$(dc exec -T api python -m app.cli users list 2>/dev/null || true)
    if grep -qw "$SMOKE_USER" <<<"$existing"; then
        echo "It exists already. For a new token run:"
        echo "  cd $DEPLOY_PATH && docker compose exec api python -m app.cli users new-token $SMOKE_USER"
    else
        echo "Its token is printed once below. Put it in the GitHub secret SMOKE_TOKEN."
        dc exec -T api python -m app.cli users add "$SMOKE_USER"
    fi
fi

# --- What to put into GitHub ---------------------------------------------------
say "Done. Now set these on GitHub (Settings -> Secrets and variables -> Actions)"
cat <<EOF
Repository variable:
  DEPLOY_HOST          $DOMAIN
Environment "production", variables:
  DEPLOY_USER          $DEPLOY_USER
  DEPLOY_PATH          $DEPLOY_PATH
  DEPLOY_URL           https://$DOMAIN
Environment "production", secrets:
  DEPLOY_SSH_KEY       the contents of the private key file (agentforge_deploy, not .pub)
  SMOKE_TOKEN          the smoke user's token from above
  DEPLOY_KNOWN_HOSTS   these lines (this server's host keys):
EOF
for f in /etc/ssh/ssh_host_ed25519_key.pub /etc/ssh/ssh_host_ecdsa_key.pub /etc/ssh/ssh_host_rsa_key.pub; do
    if [[ -f "$f" ]]; then printf '%s %s\n' "$DOMAIN" "$(cut -d' ' -f1,2 "$f")"; fi
done
cat <<EOF

Then open https://$DOMAIN in a browser, and create your own user:
  cd $DEPLOY_PATH && docker compose exec api python -m app.cli users add <your name>
EOF

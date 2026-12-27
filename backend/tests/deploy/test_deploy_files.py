"""M17: the deployment files say what docs/DEPLOY.md promises.

Docker is not needed to run these: they read docker-compose.yml, the
Dockerfiles, the Caddyfile and the workflows. CI's release workflow builds
and runs the real stack.
"""

from __future__ import annotations

import re

import pytest
import yaml

from app.core.config import BASE_DIR, Settings, settings

ROOT = BASE_DIR.parent
COMPOSE_VARS = {"POSTGRES_PASSWORD", "SITE_ADDRESS", "HTTP_PORT", "HTTPS_PORT"}


@pytest.fixture(scope="module")
def compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def workflow(name: str) -> dict:
    data = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    data["on"] = data.pop(True, data.get("on"))  # YAML 1.1 reads "on" as true
    return data


def test_services(compose):
    assert set(compose["services"]) == {"db", "api", "worker", "web"}


def test_only_the_web_container_is_published(compose):
    published = {name for name, s in compose["services"].items() if s.get("ports")}
    assert published == {"web"}


def test_no_password_is_written_in_the_compose_file(compose):
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "${POSTGRES_PASSWORD:?" in text  # compose refuses to start without one
    db_env = compose["services"]["db"]["environment"]
    assert db_env["POSTGRES_PASSWORD"].startswith("${POSTGRES_PASSWORD:?")
    for name in ("api", "worker"):
        url = compose["services"][name]["environment"]["DATABASE_URL"]
        assert ":${POSTGRES_PASSWORD:?" in url and url.startswith("postgresql+psycopg2://")


def test_api_queues_and_the_worker_runs(compose):
    api, worker = compose["services"]["api"], compose["services"]["worker"]
    assert api["environment"]["JOBS_RUNNER"] == worker["environment"]["JOBS_RUNNER"] == "worker"
    assert worker["command"] == ["python", "-m", "app.cli", "worker"]
    assert worker["environment"]["WORKER_NAME"]  # fixed, so a restart is not "another worker"
    assert api["image"] == worker["image"]


def test_the_worker_gets_time_to_stop(compose):
    grace = compose["services"]["worker"]["stop_grace_period"]
    assert int(grace.rstrip("s")) > settings.WORKER_SHUTDOWN_GRACE_SECONDS


def test_api_and_worker_share_the_screenshots(compose):
    default = Settings.model_fields["JOB_SCREENSHOTS_DIR"].default  # tests use a temp folder
    target = "/app/" + default.relative_to(BASE_DIR).as_posix()
    for name in ("api", "worker"):
        assert f"screenshots:{target}" in compose["services"][name]["volumes"]


def test_startup_order_waits_for_health(compose):
    services = compose["services"]
    assert services["api"]["depends_on"]["db"]["condition"] == "service_healthy"
    assert services["worker"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert "healthcheck" in services["db"]


def test_published_images_name_their_repository(compose):
    """GitHub's registry refuses a new package from a workflow without this label."""
    for name in ("api", "web"):
        labels = compose["services"][name]["build"]["labels"]
        assert labels["org.opencontainers.image.source"] == "${AGENTFORGE_SOURCE_URL:-}"
    rel = workflow("release.yml")
    (push,) = [s for s in rel["jobs"]["publish"]["steps"] if s.get("name") == "Build and push"]
    assert push["env"]["AGENTFORGE_SOURCE_URL"] == "${{ github.server_url }}/${{ github.repository }}"


def test_backend_image():
    text = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM mcr\.microsoft\.com/playwright/python:v\$\{PLAYWRIGHT_VERSION\}-noble$", text, re.M)
    assert '"playwright==${PLAYWRIGHT_VERSION}"' in text  # the browsers match the package
    assert re.search(r"^USER pwuser$", text, re.M)
    assert "HEALTHCHECK" in text
    assert "app.cli migrate &&" in text


@pytest.mark.parametrize("pattern", [".env", ".venv/", "*.db", "artifacts/", "tests/"])
def test_backend_image_leaves_out(pattern):
    lines = (ROOT / "backend" / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert pattern in lines


def test_web_image_leaves_out_secrets_and_modules():
    lines = (ROOT / "frontend" / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert {".env", "node_modules/"} <= set(lines)


def test_caddy_streams_the_api_and_sets_headers():
    text = (ROOT / "frontend" / "Caddyfile").read_text(encoding="utf-8")
    api = text[text.index("handle /api/*"):]
    assert "flush_interval -1" in api[: api.index("}\n\t}")]
    for header in ("X-Content-Type-Options nosniff", "X-Frame-Options DENY", "Referrer-Policy no-referrer"):
        assert header in text
    assert "try_files {path} /index.html" in text


def test_env_example_names_only_real_settings():
    keys = re.findall(r"^([A-Z][A-Z0-9_]*)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M)
    unknown = set(keys) - set(Settings.model_fields) - COMPOSE_VARS
    assert unknown == set()
    assert re.search(r"^POSTGRES_PASSWORD=$", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M)


def test_ci_runs_on_branches_and_when_called():
    ci = workflow("ci.yml")
    assert ci["on"]["push"] == {"branches": ["**"]}
    assert "workflow_call" in ci["on"]


def test_release_workflow():
    rel = workflow("release.yml")
    assert rel["on"] == {"push": {"tags": ["v*"]}}
    jobs = rel["jobs"]
    assert jobs["test"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["stack"]["needs"] == "test"
    assert jobs["publish"]["needs"] == "stack"
    assert jobs["deploy"]["needs"] == "publish"
    assert jobs["deploy"]["if"] == "vars.DEPLOY_HOST != ''"
    assert rel["permissions"] == {"contents": "read"}
    assert jobs["publish"]["permissions"]["packages"] == "write"
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "StrictHostKeyChecking" not in text  # the host key is pinned
    assert '::add-mask::$token' in text
    assert "--task" not in text  # no release step opens a ticketing site


# --- deploy/setup_server.sh: one-time server setup --------------------------

SETUP = ROOT / "deploy" / "setup_server.sh"
needs_posix_bash = pytest.mark.skipif(
    __import__("os").name == "nt", reason="bash on Windows may be WSL's; CI runs these on Linux"
)


def setup_text() -> str:
    return SETUP.read_text(encoding="utf-8")


def test_setup_script_has_lf_line_endings():
    assert b"\r\n" not in SETUP.read_bytes()
    assert re.search(r"^\*\.sh\s+text\s+eol=lf$", (ROOT / ".gitattributes").read_text(), re.M)


def test_setup_script_writes_only_real_settings():
    env = re.search(r'cat > "\$env_file" <<EOF\n(.*?)\nEOF', setup_text(), re.S).group(1)
    keys = re.findall(r"^#? ?([A-Z][A-Z0-9_]*)=", env, re.M)
    assert set(keys) - set(Settings.model_fields) - COMPOSE_VARS == set()
    live = dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", env, re.M))
    assert live["POSTGRES_PASSWORD"] == "$password"  # generated, never a fixed value
    assert live["SITE_ADDRESS"] == "$DOMAIN"
    assert (live["HTTP_PORT"], live["HTTPS_PORT"]) == ("80", "443")
    assert not any(k.startswith("LLM_") for k in live)  # keys are added on the server by hand


def test_setup_script_keeps_the_env_private():
    text = setup_text()
    assert "umask 077" in text and 'chmod 600 "$env_file"' in text
    assert "Keeping the existing .env." in text  # a re-run never replaces the password


def test_setup_script_matches_the_deploy_job():
    text = setup_text()
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'PREFIX="ghcr.io/${OWNER,,}/agentforge"' in text
    assert "ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/agentforge" in rel  # the same name the release pushes
    for flag in ("--no-build", "--wait"):
        assert flag in text
    # The deploy job writes into these; the script creates them for the deploy user.
    assert '"$DEPLOY_PATH/backend" "$DEPLOY_PATH/frontend"' in text
    assert "users add" in text and "--task" not in text


@needs_posix_bash
def test_setup_script_parses():
    import subprocess

    assert subprocess.run(["bash", "-n", str(SETUP)]).returncode == 0


@needs_posix_bash
@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "--domain is required"),
        (["--domain", "not a name"], "not a DNS name"),
        (["--domain", "localhost"], "not a DNS name"),
        (["--domain", "a.example.com", "--tag", "x;rm"], "not an image tag"),
        (["--domain", "a.example.com", "--repo", "noslash"], "OWNER/NAME"),
        (["--domain", "a.example.com", "--path", "relative"], "must be absolute"),
        (["--domain", "a.example.com", "--bogus"], "unknown option"),
    ],
)
def test_setup_script_rejects_bad_arguments_before_changing_anything(args, message):
    import subprocess

    out = subprocess.run(["bash", str(SETUP), *args], capture_output=True, text=True, timeout=30)
    assert out.returncode == 1
    assert message in out.stderr

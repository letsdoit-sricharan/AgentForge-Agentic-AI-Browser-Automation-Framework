"""Suite-wide pytest configuration.

KNOWN_FAILURES lists tests that fail because of real, already-reported bugs
that a later plan module (docs/PLAN.md) will fix. They are marked
``xfail(strict=True)``: the suite stays green while the bug exists, and the
moment the fix lands the test XPASSes, strict mode turns that into a failure,
and the entry must be deleted from this list.
"""

import os
import socket

import pytest

# Fixtures for the offline end-to-end tests (fixture site, headless page).
pytest_plugins = ["tests.e2e.fixtures"]

KNOWN_FAILURES: dict[str, str] = {}


# ---------------------------------------------------------------------------
# Network guard: tests must never reach the internet (live sites, paid APIs).
# Every outbound socket connection from this Python process to a non-loopback
# address is refused. Because the code under test often swallows exceptions,
# each attempt is also recorded and the whole run is failed at the end.
# Browser processes launched by Playwright are separate processes and are not
# covered: browser tests must only open local files.
# Opt out locally with AGENTFORGE_ALLOW_NETWORK=1 (never in CI).
# ---------------------------------------------------------------------------
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "0.0.0.0"}
_blocked_connections: list[str] = []


class NetworkBlockedError(OSError):
    pass


def _is_loopback(address) -> bool:
    if not isinstance(address, tuple):  # AF_UNIX path or similar
        return True
    host = str(address[0])
    return host in _LOOPBACK or host.startswith("127.")


def _install_network_guard() -> None:
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def check(address) -> None:
        if not _is_loopback(address):
            _blocked_connections.append(repr(address))
            raise NetworkBlockedError(f"Network access blocked in tests: {address!r}")

    def guarded_connect(self, address):
        check(address)
        return original_connect(self, address)

    def guarded_connect_ex(self, address):
        check(address)
        return original_connect_ex(self, address)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "file_db: the stores use SQLite files in the test's folder, not one shared in-memory connection "
        "(for tests where a real server answers requests from several threads at once)",
    )
    if os.environ.get("AGENTFORGE_ALLOW_NETWORK") != "1":
        _install_network_guard()


def pytest_sessionfinish(session, exitstatus):
    if _blocked_connections:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter):
    if _blocked_connections:
        terminalreporter.section("network guard", red=True)
        for address in _blocked_connections:
            terminalreporter.line(f"blocked outbound connection to {address}")


@pytest.fixture(autouse=True)
def no_llm_keys(monkeypatch):
    """No test may use a real LLM key, even if backend/.env has one.

    With the keys blank every LLM client is a DisabledClient; tests that
    exercise the LLM path pass a FakeLLMClient or a mocked transport.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_FALLBACK_API_KEY", "")


def _db_url(request, tmp_path, name: str) -> str:
    """An empty database for one store of one test.

    In memory by default: fast, and one connection shared by every thread
    (StaticPool). That is only safe while one thread at a time uses it. Where
    a real server answers a browser, several worker threads query at once and
    sharing one sqlite3 connection crashed CI with a segfault (Python 3.13,
    Linux): ``file_db`` tests get a file per store, so each thread opens its
    own connection, as in production.
    """
    if request.node.get_closest_marker("file_db"):
        return f"sqlite:///{(tmp_path / f'{name}.db').as_posix()}"
    return "sqlite://"


@pytest.fixture(autouse=True)
def job_store(request, tmp_path):
    """Every test gets its own empty in-memory job database, never agentforge.db."""
    from app.jobs.store import JobStore, set_job_store

    store = JobStore(_db_url(request, tmp_path, "jobs"))
    set_job_store(store)
    yield store
    set_job_store(None)
    store.dispose()


def pytest_collection_modifyitems(config, items):
    for item in items:
        nodeid = item.nodeid.replace("\\", "/")
        reason = KNOWN_FAILURES.get(nodeid)
        if reason:
            item.add_marker(pytest.mark.xfail(reason=reason, strict=True))


@pytest.fixture(autouse=True)
def fix_store(request, tmp_path):
    """Every test gets its own empty recovery-fix cache (M11), never agentforge.db."""
    from app.recovery.fix_store import FixStore, set_fix_store

    store = FixStore(_db_url(request, tmp_path, "fixes"))
    set_fix_store(store)
    yield store
    set_fix_store(None)
    store.dispose()


@pytest.fixture(autouse=True)
def job_screenshots(tmp_path, monkeypatch):
    """Job screenshots (M13) go to the test's own folder, never artifacts/."""
    from app.core.config import settings

    folder = tmp_path / "job-screenshots"
    monkeypatch.setattr(settings, "JOB_SCREENSHOTS_DIR", folder)
    return folder


@pytest.fixture(autouse=True)
def log_files(tmp_path, monkeypatch):
    """Log files (M14) go to the test's own folder, never backend/logs/."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "LOG_TO_FILE", False)
    return tmp_path / "logs"


@pytest.fixture(autouse=True)
def user_store(request, tmp_path, monkeypatch):
    """Every test gets its own empty user store (M16), never agentforge.db,
    and no rate limits (tests/security turns them on where it tests them)."""
    from app.auth import UserStore, limiter, set_user_store
    from app.core.config import settings

    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 0)
    monkeypatch.setattr(settings, "RATE_LIMIT_TASKS_PER_MINUTE", 0)
    monkeypatch.setattr(settings, "RATE_LIMIT_SIGNIN_PER_MINUTE", 0)
    limiter.reset()
    store = UserStore(_db_url(request, tmp_path, "users"))
    set_user_store(store)
    yield store
    set_user_store(None)
    store.dispose()
    limiter.reset()


@pytest.fixture(autouse=True)
def task_store(request, tmp_path):
    """Every test gets its own empty conversation store (M12), never agentforge.db."""
    from app.conversation.store import TaskStore, set_task_store

    store = TaskStore(_db_url(request, tmp_path, "tasks"))
    set_task_store(store)
    yield store
    set_task_store(None)
    store.dispose()


@pytest.fixture(autouse=True)
def preference_store(request, tmp_path):
    """Every test gets its own empty preference store (M18), never agentforge.db."""
    from app.preferences import PreferenceStore, set_preference_store

    store = PreferenceStore(_db_url(request, tmp_path, "preferences"))
    set_preference_store(store)
    yield store
    set_preference_store(None)
    store.dispose()


@pytest.fixture(autouse=True)
def watch_store(request, tmp_path):
    """Every test gets its own empty watch store (M19), never agentforge.db."""
    from app.watches import WatchStore, set_watch_store

    store = WatchStore(_db_url(request, tmp_path, "watches"))
    set_watch_store(store)
    yield store
    set_watch_store(None)
    store.dispose()


@pytest.fixture(autouse=True)
def notification_store(request, tmp_path):
    """Every test gets its own empty notification store (M19)."""
    from app.notifications import NotificationStore, set_notification_store

    store = NotificationStore(_db_url(request, tmp_path, "notifications"))
    set_notification_store(store)
    yield store
    set_notification_store(None)
    store.dispose()

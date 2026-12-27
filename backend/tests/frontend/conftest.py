"""Keep each test's call outcome on its item, so a fixture can tell a failure
apart at teardown (pytest's documented recipe)."""

from __future__ import annotations

import pytest


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    report = yield
    setattr(item, f"rep_{report.when}", report)
    return report

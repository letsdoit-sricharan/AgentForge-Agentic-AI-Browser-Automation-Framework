"""
Error types that plugin code is expected to handle.

``BROWSER_ERRORS`` is what a page object or step may catch when an optional
browser interaction fails (a popup that isn't there, a probe that times
out). Everything else, such as programming errors (AttributeError,
TypeError, KeyError), must propagate so bugs are not hidden.
"""

from __future__ import annotations

from app.actions.exceptions import ActionError
from app.browser_engine.exceptions.browser_errors import BrowserEngineError

BROWSER_ERRORS: tuple[type[Exception], ...] = (BrowserEngineError, ActionError)

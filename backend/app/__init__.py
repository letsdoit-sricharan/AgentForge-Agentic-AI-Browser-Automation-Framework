"""
AgentForge Backend Application.
"""

import sys

if sys.version_info < (3, 10):  # pragma: no cover - guard for wrong interpreter
    raise RuntimeError(
        "AgentForge needs Python 3.10 or newer, but this is Python "
        f"{sys.version.split()[0]} ({sys.executable}). "
        "Use the project virtualenv: backend/.venv/Scripts/python.exe (Windows) "
        "or backend/.venv/bin/python (Linux/macOS)."
    )

"""Where runtime artifacts (screenshots, page dumps) are written.

Every generated file goes under ``settings.ARTIFACTS_DIR`` instead of the
current working directory, so runs never litter the source tree.
"""

from pathlib import Path

from app.core.config import settings


def artifact_path(name: str) -> Path:
    """Return ``ARTIFACTS_DIR / name``, creating the directory if needed.

    ``name`` may contain sub-folders (e.g. ``"bookmyshow/step_x.png"``) but
    must stay inside the artifacts directory.
    """
    root = Path(settings.ARTIFACTS_DIR).resolve()
    path = (root / name).resolve()
    if root != path and root not in path.parents:
        raise ValueError(f"Artifact path escapes the artifacts directory: {name!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path

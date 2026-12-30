"""A throwaway copy of the tree to run a script in.

What `fuzz.py` and `mutant.py` do cannot be done in place: one plays with the real save
code, the other breaks the source on purpose. The copy has its own `saves/` and `logs/` and
no `models/`, so nothing in it reaches the player's save, their settings or the card, and
several can run side by side.
"""

import contextlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import harness


@contextlib.contextmanager
def sandbox(ref=None):
    """The working tree's `scripts` and `src`, or `src` as it was at `ref`. Gone on exit."""
    with tempfile.TemporaryDirectory(prefix="rpg-ai-sandbox-") as name:
        root = Path(name)
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(harness.REPO / "scripts", root / "scripts", ignore=ignore)
        if ref is None:
            shutil.copytree(harness.REPO / "src", root / "src", ignore=ignore)
        else:
            packed = subprocess.run(
                ["git", "archive", ref, "src"], cwd=harness.REPO, check=True, stdout=subprocess.PIPE
            ).stdout
            with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
                archive.extractall(root, filter="data")
        for folder in ("saves", "logs"):
            (root / folder).mkdir()
        yield root


def child_env():
    """The hash seed is pinned here so `harness.boot` has no reason to re-exec, which would
    drop whatever the child patched before booting."""
    env = {**os.environ, "PYTHONHASHSEED": "0", "PYGAME_HIDE_SUPPORT_PROMPT": "1"}
    env.pop("RPG_AI_SRC", None)
    return env

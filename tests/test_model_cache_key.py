"""The workflows' HuggingFace cache key must follow the embedding model (#163).

An exact-key hit restores the cache and never saves it again, so a key that outlives
its model keeps restoring the wrong files. The key was once a hand-maintained literal,
and a model swap updated it in one workflow and not the other.

Deriving it with ``hashFiles`` fixes that only while the hashed path names the model:
``hashFiles`` returns an empty string, without failing, for a path that matches nothing.
Moving the embedder would quietly turn the key back into a constant.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from jobscout.ranking.embedder import ProfileEmbedder

_REPO_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"
_MODEL_CACHE_PATH = "~/.cache/huggingface"
_DERIVED_KEY = re.compile(r"^huggingface-\$\{\{ hashFiles\('([^'*]+)'\) \}\}$")


def _model_cache_keys() -> dict[str, str]:
    """Map each workflow that caches the model to its cache key.

    Read as text because PyYAML is not a declared dependency; see
    ``test_required_checks.py``.
    """
    keys: dict[str, str] = {}
    for workflow in sorted(_WORKFLOWS.glob("*.yml")):
        for step in re.split(r"(?m)^ +- ", workflow.read_text(encoding="utf-8")):
            path = re.search(r"(?m)^ +path: *(\S+) *$", step)
            if path is None or path.group(1) != _MODEL_CACHE_PATH:
                continue
            key = re.search(r"(?m)^ +key: *(.+?) *$", step)
            assert key, f"{workflow.name} caches the model without a readable key"
            keys[workflow.name] = key.group(1)
    return keys


def test_workflows_share_one_model_cache_key():
    keys = _model_cache_keys()
    assert {"tests.yml", "daily_run.yml"} <= keys.keys(), (
        f"expected both workflows to cache the model, found {sorted(keys)}"
    )
    assert len(set(keys.values())) == 1, f"model cache keys differ: {keys}"


@pytest.mark.parametrize("workflow", ["tests.yml", "daily_run.yml"])
def test_model_cache_key_hashes_the_file_naming_the_model(workflow: str):
    key = _model_cache_keys()[workflow]
    derived = _DERIVED_KEY.match(key)
    assert derived, f"{workflow}: {key!r} is not derived from a single source file"

    source = _REPO_ROOT / derived.group(1)
    assert source.is_file(), (
        f"{workflow} hashes {derived.group(1)}, which does not exist; hashFiles would "
        "return an empty string and the key would stop tracking the model"
    )

    model = inspect.signature(ProfileEmbedder).parameters["model_name"].default
    assert f'"{model}"' in source.read_text(encoding="utf-8"), (
        f"{workflow} hashes {derived.group(1)}, which does not name {model}"
    )

import os
import time
from pathlib import Path

import pytest

from altdock.auth.browser import PROFILE_PREFIX, remove_stale_profiles


def test_removes_only_old_login_profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    old = tmp_path / f"{PROFILE_PREFIX}old"
    new = tmp_path / f"{PROFILE_PREFIX}new"
    other = tmp_path / "something-else"
    for folder in (old, new, other):
        folder.mkdir()
    (old / "Cookies").write_text("x")
    stale = time.time() - 7200
    os.utime(old, (stale, stale))
    os.utime(other, (stale, stale))
    remove_stale_profiles()
    assert not old.exists() and new.exists() and other.exists()

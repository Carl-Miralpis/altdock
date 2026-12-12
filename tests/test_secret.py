import pickle

import pytest

from altdock.security.secret import Secret


def test_secret_hides_value_everywhere() -> None:
    s = Secret("hunter2")
    assert "hunter2" not in repr(s)
    assert "hunter2" not in str(s)
    assert "hunter2" not in f"{s}"
    assert "hunter2" not in f"{[s]}"


def test_reveal_returns_value() -> None:
    assert Secret("abc").reveal() == "abc"


def test_equality_and_truthiness() -> None:
    assert Secret("a") == Secret("a")
    assert Secret("a") != Secret("b")
    assert Secret("a") != "a"
    assert Secret("x")
    assert not Secret("")


def test_secret_is_unhashable_and_unpicklable() -> None:
    with pytest.raises(TypeError):
        hash(Secret("a"))
    with pytest.raises(TypeError):
        pickle.dumps(Secret("a"))

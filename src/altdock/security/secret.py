"""A string wrapper that refuses to leak itself into logs, reprs or pickles."""

from __future__ import annotations

import hmac
from typing import NoReturn


class Secret:
    """Holds a sensitive string (cookie, password).

    ``repr``/``str``/f-strings all show ``***``. The real value is only available
    through :meth:`reveal`, which makes every use of a secret easy to grep for.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the underlying string. Call this as late as possible."""
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    def __str__(self) -> str:
        return "***"

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return hmac.compare_digest(self._value.encode(), other._value.encode())

    __hash__ = None  # type: ignore[assignment]

    def __reduce__(self) -> NoReturn:
        raise TypeError("Secret objects cannot be pickled")

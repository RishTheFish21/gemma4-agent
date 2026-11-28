"""Minimal stand-in for the `inline_snapshot` test helper, which is not installed in this environment.

Only the read side is provided: `snapshot(value)` is the stored value itself, so `assert x == snapshot(v)`
compares x with v exactly as the real library does when it is not asked to rewrite snapshots.
"""
from typing import Any, Generic, TypeVar

__all__ = ["snapshot", "Snapshot", "Is", "external", "outsource"]

T = TypeVar("T")


class _Missing:
    def __eq__(self, other: Any) -> bool:  # an empty snapshot() never matches silently
        return False

    def __repr__(self) -> str:
        return "snapshot()"


def snapshot(value: Any = _Missing(), **_: Any) -> Any:
    return value


class Snapshot(Generic[T]):
    """Type alias used in annotations: `def f(expected: Snapshot[int])`."""


class Is:
    """`Is(value)` marks a runtime value inside a snapshot; it compares equal to that value."""

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: Any) -> bool:
        return self.value == other

    def __ne__(self, other: Any) -> bool:
        return not self.value == other

    def __hash__(self) -> int:
        return hash(self.value)

    def __repr__(self) -> str:
        return repr(self.value)


def external(*_: Any, **__: Any) -> Any:
    raise NotImplementedError("inline_snapshot.external is not available in this environment")


def outsource(*_: Any, **__: Any) -> Any:
    raise NotImplementedError("inline_snapshot.outsource is not available in this environment")

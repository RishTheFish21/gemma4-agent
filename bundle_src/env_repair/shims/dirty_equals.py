"""Minimal stand-in for the `dirty_equals` test helper, which is not installed in this environment.

Each object compares equal to the values it describes, e.g. `{"a": 1, "b": 2} == IsPartialDict(a=1)`.
Combine with `|` (either), `&` (both) and `~` (not).
"""
import re
import uuid
from typing import Any

__all__ = [
    "DirtyEquals", "AnyThing", "IsOneOf", "IsInstance", "HasRepr", "HasName", "HasAttributes", "IsNone",
    "IsTrueLike", "IsFalseLike", "IsDict", "IsPartialDict", "IsStrictDict", "IsIgnoreDict", "IsList", "IsTuple",
    "IsListOrTuple", "Contains", "HasLen", "IsStr", "IsBytes", "IsAnyStr", "IsNumber", "IsNumeric", "IsInt",
    "IsFloat", "IsPositive", "IsNegative", "IsNonNegative", "IsNonPositive", "IsPositiveInt", "IsNegativeInt",
    "IsPositiveFloat", "IsNegativeFloat", "IsApprox", "IsUUID", "IsJson", "IsUrl",
]


class _Meta(type):
    """Lets a type stand for an instance made with no arguments: `value == AnyThing`, `IsInt | IsStr`."""

    def __eq__(cls, other: Any) -> bool:
        if cls is other:
            return True
        if cls.__dict__.get("_base", False) or isinstance(other, type):
            return False
        try:
            return cls() == other
        except TypeError:  # the type needs arguments
            return False

    def __ne__(cls, other: Any) -> bool:
        return not _Meta.__eq__(cls, other)

    def __hash__(cls) -> int:
        return type.__hash__(cls)

    def __or__(cls, other: Any) -> "DirtyEquals":
        return _Or(cls, other)

    def __ror__(cls, other: Any) -> "DirtyEquals":
        return _Or(other, cls)

    def __and__(cls, other: Any) -> "DirtyEquals":
        return _And(cls, other)

    def __invert__(cls) -> "DirtyEquals":
        return _Not(cls)


class DirtyEquals(metaclass=_Meta):
    _base = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._args, self._kwargs = args, kwargs

    def equals(self, other: Any) -> bool:
        raise NotImplementedError

    def __eq__(self, other: Any) -> bool:
        try:
            return bool(self.equals(other))
        except (TypeError, ValueError, AttributeError, KeyError, IndexError):
            return False

    def __ne__(self, other: Any) -> bool:
        return not self.__eq__(other)

    __hash__ = None  # type: ignore[assignment]

    def __or__(self, other: Any) -> "DirtyEquals":
        return _Or(self, other)

    def __ror__(self, other: Any) -> "DirtyEquals":
        return _Or(other, self)

    def __and__(self, other: Any) -> "DirtyEquals":
        return _And(self, other)

    def __invert__(self) -> "DirtyEquals":
        return _Not(self)

    def __repr__(self) -> str:
        parts = [repr(a) for a in self._args] + [f"{k}={v!r}" for k, v in self._kwargs.items()]
        return f"{type(self).__name__}({', '.join(parts)})"


class _Or(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return any(a == other for a in self._args)

    def __repr__(self) -> str:
        return " | ".join(repr(a) for a in self._args)


class _And(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return all(a == other for a in self._args)

    def __repr__(self) -> str:
        return " & ".join(repr(a) for a in self._args)


class _Not(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return not (self._args[0] == other)

    def __repr__(self) -> str:
        return f"~{self._args[0]!r}"


class AnyThing(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return True


class IsOneOf(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return any(a == other for a in self._args)


class _Generic(_Meta):
    def __getitem__(cls, item: Any) -> Any:  # IsInstance[Foo]
        return cls(item)


class IsInstance(DirtyEquals, metaclass=_Generic):
    def __init__(self, expected_type: Any, *, only_direct_instance: bool = False) -> None:
        super().__init__(expected_type)
        self.expected_type, self.only_direct = expected_type, only_direct_instance

    def equals(self, other: Any) -> bool:
        if self.only_direct:
            return type(other) is self.expected_type
        return isinstance(other, self.expected_type)


class HasRepr(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return self._args[0] == repr(other)


class HasName(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return self._args[0] == getattr(other, "__name__", getattr(type(other), "__name__", None))


class HasAttributes(DirtyEquals):
    def equals(self, other: Any) -> bool:
        want = dict(*self._args, **self._kwargs)
        return all(hasattr(other, k) and v == getattr(other, k) for k, v in want.items())


class IsNone(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return other is None


IsNone = IsNone()  # type: ignore[misc,assignment]  # used without calling, like the real one


class IsTrueLike(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return bool(other)


class IsFalseLike(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return not bool(other)


class IsDict(DirtyEquals):
    """IsDict(a=1) or IsDict({"a": 1}); .settings(partial=..., ignore=..., strict=...) like the real one."""

    _partial = False
    _strict = False
    _ignore: Any = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.expected = dict(*args, **kwargs)

    def settings(self, *, strict: Any = None, partial: Any = None, ignore: Any = None) -> "IsDict":
        new = type(self)(self.expected)
        new._partial = self._partial if partial is None else partial
        new._strict = self._strict if strict is None else strict
        new._ignore = self._ignore if ignore is None else ignore
        return new

    def _dropped(self, key: Any, value: Any) -> bool:
        ig = self._ignore
        if ig is None:
            return False
        if callable(ig):
            return bool(ig(value))
        return any(value is i or (type(value) is type(i) and value == i) for i in ig) if _hashless(ig) else value in ig

    def equals(self, other: Any) -> bool:
        if not isinstance(other, dict):
            return False
        exp = self.expected
        if self._ignore is not None:
            other = {k: v for k, v in other.items() if not self._dropped(k, v)}
            exp = {k: v for k, v in exp.items() if not self._dropped(k, v)}
        if self._partial:
            other = {k: v for k, v in other.items() if k in exp}
        if set(other) != set(exp) or any(not (exp[k] == other[k]) for k in exp):
            return False
        return not self._strict or list(other) == list(exp)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.expected!r})"


def _hashless(seq: Any) -> bool:
    try:
        for i in seq:
            hash(i)
        return False
    except TypeError:
        return True


class IsPartialDict(IsDict):
    _partial = True


class IsStrictDict(IsDict):
    _strict = True


class IsIgnoreDict(IsDict):
    _ignore = (None,)


class IsListOrTuple(DirtyEquals):
    """IsList(1, 2), IsList(1, 2, check_order=False), IsList(length=3), IsList(positions={0: 1})."""

    types: Any = (list, tuple)

    def __init__(self, *items: Any, positions: Any = None, check_order: bool = True, length: Any = None) -> None:
        super().__init__(*items)
        self.items, self.positions, self.check_order, self.length = list(items), positions, check_order, length

    def equals(self, other: Any) -> bool:
        if not isinstance(other, self.types):
            return False
        n = len(other)
        ln = self.length
        if ln is not None:
            if isinstance(ln, tuple):
                lo, hi = ln[0], ln[1]
                if n < lo or (hi is not ... and hi is not None and n > hi):
                    return False
            elif n != ln:
                return False
        if self.positions is not None:
            return all(-n <= i < n and v == other[i] for i, v in self.positions.items())
        if not self.items and ln is not None:
            return True
        if self.check_order:
            return n == len(self.items) and all(e == o for e, o in zip(self.items, other))
        if n != len(self.items):
            return False
        left = list(other)
        for e in self.items:  # every expected item must pair with a different actual item
            for j, o in enumerate(left):
                if e == o:
                    del left[j]
                    break
            else:
                return False
        return True

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(repr(i) for i in self.items)})"


class IsList(IsListOrTuple):
    types = list


class IsTuple(IsListOrTuple):
    types = tuple


class Contains(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return all(a in other for a in self._args)


class HasLen(DirtyEquals):
    def equals(self, other: Any) -> bool:
        n = len(other)
        if len(self._args) == 1:
            return n == self._args[0]
        lo, hi = self._args[0], self._args[1]
        return n >= lo and (hi is ... or hi is None or n <= hi)


class IsAnyStr(DirtyEquals):
    types: Any = (str, bytes)

    def __init__(self, *, min_length: Any = None, max_length: Any = None, case: Any = None, regex: Any = None,
                 regex_flags: int = 0) -> None:
        kw = {k: v for k, v in dict(min_length=min_length, max_length=max_length, case=case, regex=regex).items()
              if v is not None}
        super().__init__(**kw)
        self.min_length, self.max_length, self.case, self.regex, self.flags = (min_length, max_length, case, regex,
                                                                               regex_flags)

    def equals(self, other: Any) -> bool:
        if type(other) not in (self.types if isinstance(self.types, tuple) else (self.types,)) and not isinstance(
                other, self.types):
            return False
        if self.min_length is not None and len(other) < self.min_length:
            return False
        if self.max_length is not None and len(other) > self.max_length:
            return False
        if self.case == "upper" and not other.isupper():
            return False
        if self.case == "lower" and not other.islower():
            return False
        if self.regex is not None:
            rx = self.regex
            if isinstance(other, bytes) and isinstance(rx, str):
                rx = rx.encode()
            if hasattr(rx, "fullmatch"):
                return rx.fullmatch(other) is not None
            return re.fullmatch(rx, other, self.flags) is not None
        return True


class IsStr(IsAnyStr):
    types = str


class IsBytes(IsAnyStr):
    types = bytes


class IsNumeric(DirtyEquals):
    types: Any = (int, float)
    _lo_excl: Any = None
    _hi_excl: Any = None
    _lo_incl: Any = None
    _hi_incl: Any = None

    def __init__(self, *, exactly: Any = None, approx: Any = None, delta: Any = None, gt: Any = None, lt: Any = None,
                 ge: Any = None, le: Any = None) -> None:
        kw = {k: v for k, v in dict(exactly=exactly, approx=approx, delta=delta, gt=gt, lt=lt, ge=ge, le=le).items()
              if v is not None}
        super().__init__(**kw)
        self.exactly, self.approx, self.delta = exactly, approx, delta
        self.gt = self._lo_excl if gt is None else gt
        self.lt = self._hi_excl if lt is None else lt
        self.ge = self._lo_incl if ge is None else ge
        self.le = self._hi_incl if le is None else le

    def equals(self, other: Any) -> bool:
        if isinstance(other, bool) or not isinstance(other, self.types):
            return False
        if self.exactly is not None:
            return bool(self.exactly == other)
        if self.approx is not None:
            delta = abs(self.approx) / 100 if self.delta is None else self.delta
            return bool(abs(self.approx - other) <= delta)
        return not ((self.gt is not None and not other > self.gt) or (self.lt is not None and not other < self.lt)
                    or (self.ge is not None and not other >= self.ge) or (self.le is not None and not other <= self.le))


class IsNumber(IsNumeric):
    pass


class IsApprox(IsNumber):
    def __init__(self, approx: Any, *, delta: Any = None) -> None:
        super().__init__(approx=approx, delta=delta)


class IsPositive(IsNumber):
    _lo_excl = 0


class IsNegative(IsNumber):
    _hi_excl = 0


class IsNonNegative(IsNumber):
    _lo_incl = 0


class IsNonPositive(IsNumber):
    _hi_incl = 0


class IsInt(IsNumeric):
    types = int


class IsPositiveInt(IsInt):
    _lo_excl = 0


class IsNegativeInt(IsInt):
    _hi_excl = 0


class IsFloat(IsNumeric):
    types = float


class IsPositiveFloat(IsFloat):
    _lo_excl = 0


class IsNegativeFloat(IsFloat):
    _hi_excl = 0


class IsUUID(DirtyEquals):
    def __init__(self, version: Any = None) -> None:
        super().__init__(*(() if version is None else (version,)))
        self.version = version

    def equals(self, other: Any) -> bool:
        if isinstance(other, uuid.UUID):
            u = other
        elif isinstance(other, str):
            u = uuid.UUID(other)
            if self.version and len(other) not in (32, 36):
                return False
        else:
            return False
        return not self.version or u.version == self.version


class IsJson(DirtyEquals, metaclass=_Generic):
    def __init__(self, expected_value: Any = AnyThing(), **expected_kwargs: Any) -> None:
        super().__init__(expected_value)
        self.expected = expected_kwargs if expected_kwargs else expected_value

    def equals(self, other: Any) -> bool:
        import json
        if not isinstance(other, (str, bytes)):
            return False
        return bool(self.expected == json.loads(other))


class IsUrl(DirtyEquals):
    def equals(self, other: Any) -> bool:
        return isinstance(other, str) and re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$", other) is not None

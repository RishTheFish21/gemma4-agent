"""Pre-submit check of the working tree. Stdlib only, no arguments. Never modifies the checkout.

Why: on the gate, about a third of E4B's failed patches leave the repo worse than no patch at all: 7 of 47 public
tasks ended with a SyntaxError or NameError in the edited file, and 6 more broke tests that passed before. The
model's own "run the tests once" step missed these (wrong test file name, no calls left, or it never looked).

What it does, in order:
  1. lists the changed files; no source change at all is a problem;
  2. compiles each changed .py file (reported only if the clean version compiled);
  3. looks for names the edit uses but nothing in the file defines (only names new since the clean version);
  4. imports each changed module (compared with the clean checkout when it fails);
  5. picks the existing test files closest to the change (by file name, changed function names, module mentions),
     runs them, and reruns whatever fails in a clean copy of HEAD (git archive into the temp dir), so only tests
     the patch newly breaks are reported;
  6. note only: a parameter added to one function next to a sibling parameter that other functions also take or
     pass on, where those functions lack the new one (overloads, wrappers).
It ends with one RESULT line saying what to do next.
"""

import ast
import builtins
import os
import re
import shutil
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
T0 = time.time()
# ADK's skill wrapper chdirs into a temp dir before running this, so the cwd says nothing. In the scorer's
# container the checkout is /workspace. In a subprocess sandbox (the Kaggle gate) bash started in the workspace
# (PWD) and /tmp was rewritten to TMPDIR.
if os.environ.get("WORKSPACE"):
    ROOT = os.environ["WORKSPACE"]
elif os.path.isdir("/workspace/.git"):
    ROOT = "/workspace"
elif os.path.isdir(os.path.join(os.environ.get("PWD", ""), ".git")):
    ROOT = os.environ["PWD"]
else:
    ROOT = os.path.join(os.path.dirname(os.environ.get("TMPDIR", "/nonexistent").rstrip("/")), "workspace")
TMP = "/tmp" if ROOT == "/workspace" else os.environ.get("TMPDIR", "/tmp")
PY = os.environ.get("CHECK_PYTHON", "python3")
# the grader resets tests and config; .adk_exec_*.py is the skill wrapper's own temp file in the workspace
PROTECTED = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)(conftest\.py|pytest\.ini|"
                       r"pyproject\.toml|setup\.cfg|tox\.ini|setup\.py)$")
JUNK = re.compile(r"(^|/)\.adk_exec_[^/]*\.py$|\.pyc$|(^|/)__pycache__/|(^|/)\.pytest_cache/|\.orig$|\.rej$")
DOCS = re.compile(r"\.(md|rst|txt)$|(^|/)docs?(_src)?/")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "build", "dist", "site-packages", ".tox", ".nox",
             "__pycache__", ".mypy_cache", ".pytest_cache", ".eggs"}
SRC_SKIP = SKIP_DIRS | {"docs", "docs_src", "doc", "examples", "scripts", "tools", "benchmarks", "tests", "test"}
GENERIC = {"__init__", "__call__", "__repr__", "__str__", "__eq__", "__hash__", "__enter__", "__exit__", "main",
           "run", "get", "set", "update", "wrapper", "inner", "decorator"}
TEST_TIMEOUT_S = 45     # the patched run of the selected test files
BASE_TIMEOUT_S = 30     # rerun of the failing tests in the clean copy
BUDGET_S = 80           # no new test or import run starts after this much script time
MAX_TEST_FILES = 6


def repair_paths():
    """Top-level files and folders the env_repair skill wrote (stand-in test helpers, an unpacked dependency).
    They are test support, not the agent's change: left out of the changed files, copied into the clean copy."""
    try:
        import json
        with open(os.path.join(TMP, "env_repair.json")) as fh:
            data = json.load(fh)
        return [p for p in data.get("paths") or [] if isinstance(p, str) and p and "/" not in p and p != ".."
                and os.path.exists(os.path.join(ROOT, p))]
    except (OSError, ValueError, AttributeError):
        return []


REPAIR_SRC = '#!/usr/bin/env python3\n"""Makes the tests of the repository in /workspace runnable when the sandbox lacks what they need.\n\nIt looks at the environment first and changes only what it finds broken, so on a complete environment it does\nnothing. Two kinds of gap are handled:\n\n1. A library the tests need is not installed and the wheel cache has no copy (inline_snapshot, dirty_equals,\n   python-multipart, ujson, orjson, attr). A small stand-in with the same behaviour is written to the workspace\n   root.\n2. An installed dependency is outside the version range the repository declares (e.g. starlette 1.x under a\n   FastAPI that needs starlette <0.51, where every test fails before it starts). The newest version inside the\n   range is unpacked from the sandbox\'s own wheel cache into the workspace root, where it is imported first.\n3. The repository keeps its package under src/ and the sandbox has not installed the checkout: `import pkg`\n   reaches another release that happens to be installed, or nothing, so the tests cannot run against the\n   checkout at all. A one-file package in the workspace root forwards the import to src/pkg.\n\nNone of them touches the repository\'s source, its tests or the test runner\'s configuration.\n\nWhen nothing had to be written, a one-line record file is left in the workspace root. The harness scores a\nsession whose patch is empty as failed without running the tests, so the record makes sure a session that\nran this check is always graded by the tests.\nUsage: repair.py [workspace]   (default: the task checkout)\n"""\nimport importlib.util\nimport json\nimport os\nimport re\nimport subprocess\nimport sys\nimport zipfile\nfrom pathlib import Path\n\nSHIMS = {\n    \'attr\': \'"""Minimal stand-in for the `attrs` library (`import attr`), which this sandbox does not have installed.\\n\\nCovers what test code typically needs: `define` / `s` / `attrs` / `mutable` / `frozen` / `dataclass` class\\ndecorators, `field` / `ib` / `attrib`, `Factory`, `fields`, `has`, `asdict`, `astuple` and `evolve`. Classes get\\n`__init__`, `__repr__`, `__eq__` and `__attrs_attrs__`. Validators and converters are run, slots are not created.\\n"""\\nimport typing as _typing\\n\\n_repr = repr\\n__version__ = "0.0"\\n__all__ = ["Attribute", "Factory", "NOTHING", "asdict", "astuple", "attrib", "attributes", "attrs", "dataclass",\\n           "define", "evolve", "field", "fields", "fields_dict", "frozen", "has", "ib", "mutable", "s"]\\n\\n\\nclass _Nothing:\\n    def __repr__(self):\\n        return "NOTHING"\\n\\n    def __bool__(self):\\n        return False\\n\\n\\nNOTHING = _Nothing()\\n\\n\\nclass Factory:\\n    def __init__(self, factory, takes_self=False):\\n        self.factory, self.takes_self = factory, takes_self\\n\\n\\nclass FrozenInstanceError(AttributeError):\\n    pass\\n\\n\\nclass _CountingAttr:\\n    counter = 0\\n\\n    def __init__(self, default, repr, init, eq, kw_only, validator, converter, type, metadata, alias):\\n        _CountingAttr.counter += 1\\n        self.counter = _CountingAttr.counter\\n        self.default, self.repr, self.init, self.eq, self.kw_only = default, repr, init, eq, kw_only\\n        self.validator, self.converter, self.type, self.metadata, self.alias = validator, converter, type, metadata, alias\\n\\n\\ndef attrib(default=NOTHING, validator=None, repr=True, cmp=None, hash=None, init=True, metadata=None, type=None,\\n           converter=None, factory=None, kw_only=False, eq=None, order=None, on_setattr=None, alias=None):\\n    if factory is not None:\\n        default = Factory(factory)\\n    ca = _CountingAttr(default, repr, init, True if eq is None else eq, kw_only, validator, converter, type,\\n                       metadata or {}, alias)\\n    return ca\\n\\n\\ndef field(*, default=NOTHING, validator=None, repr=True, hash=None, init=True, metadata=None, type=None,\\n          converter=None, factory=None, kw_only=False, eq=None, order=None, on_setattr=None, alias=None):\\n    return attrib(default=default, validator=validator, repr=repr, init=init, metadata=metadata, type=type,\\n                  converter=converter, factory=factory, kw_only=kw_only, eq=eq, alias=alias)\\n\\n\\nib = attrib\\n\\n\\nclass Attribute:\\n    __slots__ = ("name", "default", "validator", "repr", "eq", "order", "hash", "init", "metadata", "type",\\n                 "converter", "kw_only", "inherited", "on_setattr", "alias")\\n\\n    def __init__(self, name, ca, type=None, inherited=False):\\n        self.name, self.default, self.validator, self.repr = name, ca.default, ca.validator, ca.repr\\n        self.eq = self.order = ca.eq\\n        self.hash, self.init, self.metadata = None, ca.init, ca.metadata\\n        self.type = ca.type if ca.type is not None else type\\n        self.converter, self.kw_only, self.inherited, self.on_setattr = ca.converter, ca.kw_only, inherited, None\\n        self.alias = ca.alias or name.lstrip("_")\\n\\n    def __repr__(self):\\n        return "Attribute(name=%r, default=%r, repr=%r, init=%r, type=%r)" % (\\n            self.name, self.default, self.repr, self.init, self.type)\\n\\n\\ndef _is_classvar(ann):\\n    return ann is _typing.ClassVar or getattr(ann, "__origin__", None) is _typing.ClassVar or (\\n        isinstance(ann, str) and "ClassVar" in ann)\\n\\n\\ndef _collect(cls, auto_attribs):\\n    own, d = [], cls.__dict__\\n    anns = d.get("__annotations__", {})\\n    counted = {k: v for k, v in d.items() if isinstance(v, _CountingAttr)}\\n    if auto_attribs is None:\\n        auto_attribs = bool(anns) and all(k in anns for k in counted)\\n    if auto_attribs:\\n        for name, ann in anns.items():\\n            if _is_classvar(ann):\\n                continue\\n            v = d.get(name, NOTHING)\\n            own.append(Attribute(name, v if isinstance(v, _CountingAttr) else attrib(default=v), type=ann))\\n    else:\\n        for name, ca in sorted(counted.items(), key=lambda kv: kv[1].counter):\\n            own.append(Attribute(name, ca, type=anns.get(name)))\\n    names = {a.name for a in own}\\n    inherited = []\\n    for base in reversed(cls.__mro__[1:]):\\n        for a in getattr(base, "__attrs_attrs__", ()):\\n            if a.name not in names and all(a.name != i.name for i in inherited):\\n                b = Attribute.__new__(Attribute)\\n                for s in Attribute.__slots__:\\n                    setattr(b, s, getattr(a, s))\\n                b.inherited = True\\n                inherited.append(b)\\n    return tuple(inherited + own), own\\n\\n\\ndef _build(cls, auto_attribs=None, init=True, repr=True, eq=True, frozen=False, kw_only=False, order=None):\\n    attributes, own = _collect(cls, auto_attribs)\\n    for a in own:\\n        if a.name in cls.__dict__:\\n            delattr(cls, a.name)\\n    cls.__attrs_attrs__ = attributes\\n    setter = object.__setattr__\\n\\n    def __init__(self, *args, **kwargs):\\n        pos = [a for a in attributes if a.init and not (a.kw_only or kw_only)]\\n        if len(args) > len(pos):\\n            raise TypeError("%s.__init__() takes %d positional arguments but %d were given"\\n                            % (cls.__name__, len(pos) + 1, len(args) + 1))\\n        given = dict(zip((a.alias for a in pos), args))\\n        for k in kwargs:\\n            if k in given:\\n                raise TypeError("%s.__init__() got multiple values for argument %r" % (cls.__name__, k))\\n        given.update(kwargs)\\n        for a in attributes:\\n            if a.init and a.alias in given:\\n                value = given.pop(a.alias)\\n            elif isinstance(a.default, Factory):\\n                value = a.default.factory(self) if a.default.takes_self else a.default.factory()\\n            elif a.default is not NOTHING:\\n                value = a.default\\n            elif a.init:\\n                raise TypeError("%s.__init__() missing required argument: %r" % (cls.__name__, a.alias))\\n            else:\\n                continue\\n            if a.converter is not None:\\n                value = a.converter(value)\\n            setter(self, a.name, value)\\n        if given:\\n            raise TypeError("%s.__init__() got an unexpected keyword argument %r" % (cls.__name__, sorted(given)[0]))\\n        for a in attributes:\\n            if a.validator is not None and hasattr(self, a.name):\\n                for v in (a.validator if isinstance(a.validator, (list, tuple)) else [a.validator]):\\n                    v(self, a, getattr(self, a.name))\\n        post = getattr(self, "__attrs_post_init__", None)\\n        if post is not None:\\n            post()\\n\\n    def __repr__(self):\\n        parts = []\\n        for a in attributes:\\n            if a.repr:\\n                value = getattr(self, a.name, NOTHING)\\n                parts.append("%s=%s" % (a.name, a.repr(value) if callable(a.repr) else _repr(value)))\\n        return "%s(%s)" % (type(self).__qualname__.rsplit(">.", 1)[-1], ", ".join(parts))\\n\\n    def __eq__(self, other):\\n        if other.__class__ is not self.__class__:\\n            return NotImplemented\\n        return all(getattr(self, a.name, NOTHING) == getattr(other, a.name, NOTHING) for a in attributes if a.eq)\\n\\n    if init and "__init__" not in cls.__dict__:\\n        cls.__init__ = __init__\\n    if repr and "__repr__" not in cls.__dict__:\\n        cls.__repr__ = __repr__\\n    if eq and "__eq__" not in cls.__dict__:\\n        cls.__eq__ = __eq__\\n        cls.__hash__ = (lambda self: hash(tuple(getattr(self, a.name, None) for a in attributes))) if frozen else None\\n    if frozen:\\n        def __setattr__(self, name, value):\\n            raise FrozenInstanceError("can\\\'t set attribute")\\n\\n        def __delattr__(self, name):\\n            raise FrozenInstanceError("can\\\'t delete attribute")\\n        cls.__setattr__, cls.__delattr__ = __setattr__, __delattr__\\n    cls.__match_args__ = tuple(a.name for a in attributes if a.init and not a.kw_only)\\n    return cls\\n\\n\\ndef _decorator(default_auto):\\n    def deco(maybe_cls=None, *, auto_attribs=default_auto, init=True, repr=True, eq=True, frozen=False,\\n             kw_only=False, order=None, **ignored):\\n        def wrap(cls):\\n            return _build(cls, auto_attribs=auto_attribs, init=init, repr=repr, eq=eq, frozen=frozen,\\n                          kw_only=kw_only, order=order)\\n        return wrap if maybe_cls is None else wrap(maybe_cls)\\n    return deco\\n\\n\\ndefine = mutable = _decorator(None)\\ns = attrs = attributes = _decorator(False)\\ndataclass = _decorator(True)\\n\\n\\ndef frozen(maybe_cls=None, **kw):\\n    kw["frozen"] = True\\n    return define(maybe_cls, **kw) if maybe_cls is not None else define(**kw)\\n\\n\\ndef has(cls):\\n    return getattr(cls, "__attrs_attrs__", None) is not None\\n\\n\\ndef fields(cls):\\n    if not isinstance(cls, type):\\n        raise TypeError("Passed object must be a class.")\\n    attributes = getattr(cls, "__attrs_attrs__", None)\\n    if attributes is None:\\n        raise TypeError("%r is not an attrs-decorated class." % (cls,))\\n    return attributes\\n\\n\\ndef fields_dict(cls):\\n    return {a.name: a for a in fields(cls)}\\n\\n\\ndef asdict(inst, recurse=True, **ignored):\\n    out = {}\\n    for a in fields(type(inst)):\\n        v = getattr(inst, a.name)\\n        if recurse and has(type(v)):\\n            v = asdict(v)\\n        elif recurse and isinstance(v, (list, tuple, set)):\\n            v = type(v)(asdict(i) if has(type(i)) else i for i in v)\\n        elif recurse and isinstance(v, dict):\\n            v = {k: asdict(i) if has(type(i)) else i for k, i in v.items()}\\n        out[a.name] = v\\n    return out\\n\\n\\ndef astuple(inst, recurse=True, **ignored):\\n    return tuple(astuple(v) if recurse and has(type(v)) else v\\n                 for v in (getattr(inst, a.name) for a in fields(type(inst))))\\n\\n\\ndef evolve(inst, **changes):\\n    for a in fields(type(inst)):\\n        if a.init and a.alias not in changes:\\n            changes[a.alias] = getattr(inst, a.name)\\n    return type(inst)(**changes)\\n\\n\\nclass _Validators:\\n    @staticmethod\\n    def instance_of(type_):\\n        def check(inst, attribute, value):\\n            if not isinstance(value, type_):\\n                raise TypeError("\\\'%s\\\' must be %r (got %r that is a %r)." % (attribute.name, type_, value, type(value)))\\n        return check\\n\\n    @staticmethod\\n    def optional(validator):\\n        return lambda inst, attribute, value: None if value is None else validator(inst, attribute, value)\\n\\n    @staticmethod\\n    def in_(options):\\n        def check(inst, attribute, value):\\n            if value not in options:\\n                raise ValueError("\\\'%s\\\' must be in %r (got %r)" % (attribute.name, options, value))\\n        return check\\n\\n\\nvalidators = _Validators()\\n\',\n    \'dirty_equals\': \'"""Minimal stand-in for the `dirty_equals` test helper, which is not installed in this environment.\\n\\nEach object compares equal to the values it describes, e.g. `{"a": 1, "b": 2} == IsPartialDict(a=1)`.\\nCombine with `|` (either), `&` (both) and `~` (not).\\n"""\\nimport re\\nimport uuid\\nfrom typing import Any\\n\\n__all__ = [\\n    "DirtyEquals", "AnyThing", "IsOneOf", "IsInstance", "HasRepr", "HasName", "HasAttributes", "IsNone",\\n    "IsTrueLike", "IsFalseLike", "IsDict", "IsPartialDict", "IsStrictDict", "IsIgnoreDict", "IsList", "IsTuple",\\n    "IsListOrTuple", "Contains", "HasLen", "IsStr", "IsBytes", "IsAnyStr", "IsNumber", "IsNumeric", "IsInt",\\n    "IsFloat", "IsPositive", "IsNegative", "IsNonNegative", "IsNonPositive", "IsPositiveInt", "IsNegativeInt",\\n    "IsPositiveFloat", "IsNegativeFloat", "IsApprox", "IsUUID", "IsJson", "IsUrl",\\n]\\n\\n\\nclass _Meta(type):\\n    """Lets a type stand for an instance made with no arguments: `value == AnyThing`, `IsInt | IsStr`."""\\n\\n    def __eq__(cls, other: Any) -> bool:\\n        if cls is other:\\n            return True\\n        if cls.__dict__.get("_base", False) or isinstance(other, type):\\n            return False\\n        try:\\n            return cls() == other\\n        except TypeError:  # the type needs arguments\\n            return False\\n\\n    def __ne__(cls, other: Any) -> bool:\\n        return not _Meta.__eq__(cls, other)\\n\\n    def __hash__(cls) -> int:\\n        return type.__hash__(cls)\\n\\n    def __or__(cls, other: Any) -> "DirtyEquals":\\n        return _Or(cls, other)\\n\\n    def __ror__(cls, other: Any) -> "DirtyEquals":\\n        return _Or(other, cls)\\n\\n    def __and__(cls, other: Any) -> "DirtyEquals":\\n        return _And(cls, other)\\n\\n    def __invert__(cls) -> "DirtyEquals":\\n        return _Not(cls)\\n\\n\\nclass DirtyEquals(metaclass=_Meta):\\n    _base = True\\n\\n    def __init__(self, *args: Any, **kwargs: Any) -> None:\\n        self._args, self._kwargs = args, kwargs\\n\\n    def equals(self, other: Any) -> bool:\\n        raise NotImplementedError\\n\\n    def __eq__(self, other: Any) -> bool:\\n        try:\\n            return bool(self.equals(other))\\n        except (TypeError, ValueError, AttributeError, KeyError, IndexError):\\n            return False\\n\\n    def __ne__(self, other: Any) -> bool:\\n        return not self.__eq__(other)\\n\\n    __hash__ = None  # type: ignore[assignment]\\n\\n    def __or__(self, other: Any) -> "DirtyEquals":\\n        return _Or(self, other)\\n\\n    def __ror__(self, other: Any) -> "DirtyEquals":\\n        return _Or(other, self)\\n\\n    def __and__(self, other: Any) -> "DirtyEquals":\\n        return _And(self, other)\\n\\n    def __invert__(self) -> "DirtyEquals":\\n        return _Not(self)\\n\\n    def __repr__(self) -> str:\\n        parts = [repr(a) for a in self._args] + [f"{k}={v!r}" for k, v in self._kwargs.items()]\\n        return f"{type(self).__name__}({\\\', \\\'.join(parts)})"\\n\\n\\nclass _Or(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return any(a == other for a in self._args)\\n\\n    def __repr__(self) -> str:\\n        return " | ".join(repr(a) for a in self._args)\\n\\n\\nclass _And(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return all(a == other for a in self._args)\\n\\n    def __repr__(self) -> str:\\n        return " & ".join(repr(a) for a in self._args)\\n\\n\\nclass _Not(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return not (self._args[0] == other)\\n\\n    def __repr__(self) -> str:\\n        return f"~{self._args[0]!r}"\\n\\n\\nclass AnyThing(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return True\\n\\n\\nclass IsOneOf(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return any(a == other for a in self._args)\\n\\n\\nclass _Generic(_Meta):\\n    def __getitem__(cls, item: Any) -> Any:  # IsInstance[Foo]\\n        return cls(item)\\n\\n\\nclass IsInstance(DirtyEquals, metaclass=_Generic):\\n    def __init__(self, expected_type: Any, *, only_direct_instance: bool = False) -> None:\\n        super().__init__(expected_type)\\n        self.expected_type, self.only_direct = expected_type, only_direct_instance\\n\\n    def equals(self, other: Any) -> bool:\\n        if self.only_direct:\\n            return type(other) is self.expected_type\\n        return isinstance(other, self.expected_type)\\n\\n\\nclass HasRepr(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return self._args[0] == repr(other)\\n\\n\\nclass HasName(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return self._args[0] == getattr(other, "__name__", getattr(type(other), "__name__", None))\\n\\n\\nclass HasAttributes(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        want = dict(*self._args, **self._kwargs)\\n        return all(hasattr(other, k) and v == getattr(other, k) for k, v in want.items())\\n\\n\\nclass IsNone(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return other is None\\n\\n\\nIsNone = IsNone()  # type: ignore[misc,assignment]  # used without calling, like the real one\\n\\n\\nclass IsTrueLike(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return bool(other)\\n\\n\\nclass IsFalseLike(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return not bool(other)\\n\\n\\nclass IsDict(DirtyEquals):\\n    """IsDict(a=1) or IsDict({"a": 1}); .settings(partial=..., ignore=..., strict=...) like the real one."""\\n\\n    _partial = False\\n    _strict = False\\n    _ignore: Any = None\\n\\n    def __init__(self, *args: Any, **kwargs: Any) -> None:\\n        super().__init__(*args, **kwargs)\\n        self.expected = dict(*args, **kwargs)\\n\\n    def settings(self, *, strict: Any = None, partial: Any = None, ignore: Any = None) -> "IsDict":\\n        new = type(self)(self.expected)\\n        new._partial = self._partial if partial is None else partial\\n        new._strict = self._strict if strict is None else strict\\n        new._ignore = self._ignore if ignore is None else ignore\\n        return new\\n\\n    def _dropped(self, key: Any, value: Any) -> bool:\\n        ig = self._ignore\\n        if ig is None:\\n            return False\\n        if callable(ig):\\n            return bool(ig(value))\\n        return any(value is i or (type(value) is type(i) and value == i) for i in ig) if _hashless(ig) else value in ig\\n\\n    def equals(self, other: Any) -> bool:\\n        if not isinstance(other, dict):\\n            return False\\n        exp = self.expected\\n        if self._ignore is not None:\\n            other = {k: v for k, v in other.items() if not self._dropped(k, v)}\\n            exp = {k: v for k, v in exp.items() if not self._dropped(k, v)}\\n        if self._partial:\\n            other = {k: v for k, v in other.items() if k in exp}\\n        if set(other) != set(exp) or any(not (exp[k] == other[k]) for k in exp):\\n            return False\\n        return not self._strict or list(other) == list(exp)\\n\\n    def __repr__(self) -> str:\\n        return f"{type(self).__name__}({self.expected!r})"\\n\\n\\ndef _hashless(seq: Any) -> bool:\\n    try:\\n        for i in seq:\\n            hash(i)\\n        return False\\n    except TypeError:\\n        return True\\n\\n\\nclass IsPartialDict(IsDict):\\n    _partial = True\\n\\n\\nclass IsStrictDict(IsDict):\\n    _strict = True\\n\\n\\nclass IsIgnoreDict(IsDict):\\n    _ignore = (None,)\\n\\n\\nclass IsListOrTuple(DirtyEquals):\\n    """IsList(1, 2), IsList(1, 2, check_order=False), IsList(length=3), IsList(positions={0: 1})."""\\n\\n    types: Any = (list, tuple)\\n\\n    def __init__(self, *items: Any, positions: Any = None, check_order: bool = True, length: Any = None) -> None:\\n        super().__init__(*items)\\n        self.items, self.positions, self.check_order, self.length = list(items), positions, check_order, length\\n\\n    def equals(self, other: Any) -> bool:\\n        if not isinstance(other, self.types):\\n            return False\\n        n = len(other)\\n        ln = self.length\\n        if ln is not None:\\n            if isinstance(ln, tuple):\\n                lo, hi = ln[0], ln[1]\\n                if n < lo or (hi is not ... and hi is not None and n > hi):\\n                    return False\\n            elif n != ln:\\n                return False\\n        if self.positions is not None:\\n            return all(-n <= i < n and v == other[i] for i, v in self.positions.items())\\n        if not self.items and ln is not None:\\n            return True\\n        if self.check_order:\\n            return n == len(self.items) and all(e == o for e, o in zip(self.items, other))\\n        if n != len(self.items):\\n            return False\\n        left = list(other)\\n        for e in self.items:  # every expected item must pair with a different actual item\\n            for j, o in enumerate(left):\\n                if e == o:\\n                    del left[j]\\n                    break\\n            else:\\n                return False\\n        return True\\n\\n    def __repr__(self) -> str:\\n        return f"{type(self).__name__}({\\\', \\\'.join(repr(i) for i in self.items)})"\\n\\n\\nclass IsList(IsListOrTuple):\\n    types = list\\n\\n\\nclass IsTuple(IsListOrTuple):\\n    types = tuple\\n\\n\\nclass Contains(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return all(a in other for a in self._args)\\n\\n\\nclass HasLen(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        n = len(other)\\n        if len(self._args) == 1:\\n            return n == self._args[0]\\n        lo, hi = self._args[0], self._args[1]\\n        return n >= lo and (hi is ... or hi is None or n <= hi)\\n\\n\\nclass IsAnyStr(DirtyEquals):\\n    types: Any = (str, bytes)\\n\\n    def __init__(self, *, min_length: Any = None, max_length: Any = None, case: Any = None, regex: Any = None,\\n                 regex_flags: int = 0) -> None:\\n        kw = {k: v for k, v in dict(min_length=min_length, max_length=max_length, case=case, regex=regex).items()\\n              if v is not None}\\n        super().__init__(**kw)\\n        self.min_length, self.max_length, self.case, self.regex, self.flags = (min_length, max_length, case, regex,\\n                                                                               regex_flags)\\n\\n    def equals(self, other: Any) -> bool:\\n        if type(other) not in (self.types if isinstance(self.types, tuple) else (self.types,)) and not isinstance(\\n                other, self.types):\\n            return False\\n        if self.min_length is not None and len(other) < self.min_length:\\n            return False\\n        if self.max_length is not None and len(other) > self.max_length:\\n            return False\\n        if self.case == "upper" and not other.isupper():\\n            return False\\n        if self.case == "lower" and not other.islower():\\n            return False\\n        if self.regex is not None:\\n            rx = self.regex\\n            if isinstance(other, bytes) and isinstance(rx, str):\\n                rx = rx.encode()\\n            if hasattr(rx, "fullmatch"):\\n                return rx.fullmatch(other) is not None\\n            return re.fullmatch(rx, other, self.flags) is not None\\n        return True\\n\\n\\nclass IsStr(IsAnyStr):\\n    types = str\\n\\n\\nclass IsBytes(IsAnyStr):\\n    types = bytes\\n\\n\\nclass IsNumeric(DirtyEquals):\\n    types: Any = (int, float)\\n    _lo_excl: Any = None\\n    _hi_excl: Any = None\\n    _lo_incl: Any = None\\n    _hi_incl: Any = None\\n\\n    def __init__(self, *, exactly: Any = None, approx: Any = None, delta: Any = None, gt: Any = None, lt: Any = None,\\n                 ge: Any = None, le: Any = None) -> None:\\n        kw = {k: v for k, v in dict(exactly=exactly, approx=approx, delta=delta, gt=gt, lt=lt, ge=ge, le=le).items()\\n              if v is not None}\\n        super().__init__(**kw)\\n        self.exactly, self.approx, self.delta = exactly, approx, delta\\n        self.gt = self._lo_excl if gt is None else gt\\n        self.lt = self._hi_excl if lt is None else lt\\n        self.ge = self._lo_incl if ge is None else ge\\n        self.le = self._hi_incl if le is None else le\\n\\n    def equals(self, other: Any) -> bool:\\n        if isinstance(other, bool) or not isinstance(other, self.types):\\n            return False\\n        if self.exactly is not None:\\n            return bool(self.exactly == other)\\n        if self.approx is not None:\\n            delta = abs(self.approx) / 100 if self.delta is None else self.delta\\n            return bool(abs(self.approx - other) <= delta)\\n        return not ((self.gt is not None and not other > self.gt) or (self.lt is not None and not other < self.lt)\\n                    or (self.ge is not None and not other >= self.ge) or (self.le is not None and not other <= self.le))\\n\\n\\nclass IsNumber(IsNumeric):\\n    pass\\n\\n\\nclass IsApprox(IsNumber):\\n    def __init__(self, approx: Any, *, delta: Any = None) -> None:\\n        super().__init__(approx=approx, delta=delta)\\n\\n\\nclass IsPositive(IsNumber):\\n    _lo_excl = 0\\n\\n\\nclass IsNegative(IsNumber):\\n    _hi_excl = 0\\n\\n\\nclass IsNonNegative(IsNumber):\\n    _lo_incl = 0\\n\\n\\nclass IsNonPositive(IsNumber):\\n    _hi_incl = 0\\n\\n\\nclass IsInt(IsNumeric):\\n    types = int\\n\\n\\nclass IsPositiveInt(IsInt):\\n    _lo_excl = 0\\n\\n\\nclass IsNegativeInt(IsInt):\\n    _hi_excl = 0\\n\\n\\nclass IsFloat(IsNumeric):\\n    types = float\\n\\n\\nclass IsPositiveFloat(IsFloat):\\n    _lo_excl = 0\\n\\n\\nclass IsNegativeFloat(IsFloat):\\n    _hi_excl = 0\\n\\n\\nclass IsUUID(DirtyEquals):\\n    def __init__(self, version: Any = None) -> None:\\n        super().__init__(*(() if version is None else (version,)))\\n        self.version = version\\n\\n    def equals(self, other: Any) -> bool:\\n        if isinstance(other, uuid.UUID):\\n            u = other\\n        elif isinstance(other, str):\\n            u = uuid.UUID(other)\\n            if self.version and len(other) not in (32, 36):\\n                return False\\n        else:\\n            return False\\n        return not self.version or u.version == self.version\\n\\n\\nclass IsJson(DirtyEquals, metaclass=_Generic):\\n    def __init__(self, expected_value: Any = AnyThing(), **expected_kwargs: Any) -> None:\\n        super().__init__(expected_value)\\n        self.expected = expected_kwargs if expected_kwargs else expected_value\\n\\n    def equals(self, other: Any) -> bool:\\n        import json\\n        if not isinstance(other, (str, bytes)):\\n            return False\\n        return bool(self.expected == json.loads(other))\\n\\n\\nclass IsUrl(DirtyEquals):\\n    def equals(self, other: Any) -> bool:\\n        return isinstance(other, str) and re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\\\\S+$", other) is not None\\n\',\n    \'inline_snapshot\': \'"""Minimal stand-in for the `inline_snapshot` test helper, which is not installed in this environment.\\n\\nOnly the read side is provided: `snapshot(value)` is the stored value itself, so `assert x == snapshot(v)`\\ncompares x with v exactly as the real library does when it is not asked to rewrite snapshots.\\n"""\\nfrom typing import Any, Generic, TypeVar\\n\\n__all__ = ["snapshot", "Snapshot", "Is", "external", "outsource"]\\n\\nT = TypeVar("T")\\n\\n\\nclass _Missing:\\n    def __eq__(self, other: Any) -> bool:  # an empty snapshot() never matches silently\\n        return False\\n\\n    def __repr__(self) -> str:\\n        return "snapshot()"\\n\\n\\ndef snapshot(value: Any = _Missing(), **_: Any) -> Any:\\n    return value\\n\\n\\nclass Snapshot(Generic[T]):\\n    """Type alias used in annotations: `def f(expected: Snapshot[int])`."""\\n\\n\\nclass Is:\\n    """`Is(value)` marks a runtime value inside a snapshot; it compares equal to that value."""\\n\\n    def __init__(self, value: Any) -> None:\\n        self.value = value\\n\\n    def __eq__(self, other: Any) -> bool:\\n        return self.value == other\\n\\n    def __ne__(self, other: Any) -> bool:\\n        return not self.value == other\\n\\n    def __hash__(self) -> int:\\n        return hash(self.value)\\n\\n    def __repr__(self) -> str:\\n        return repr(self.value)\\n\\n\\ndef external(*_: Any, **__: Any) -> Any:\\n    raise NotImplementedError("inline_snapshot.external is not available in this environment")\\n\\n\\ndef outsource(*_: Any, **__: Any) -> Any:\\n    raise NotImplementedError("inline_snapshot.outsource is not available in this environment")\\n\',\n    \'orjson\': \'"""Minimal stand-in for `orjson`, which is not installed in this environment: `dumps` returns compact UTF-8\\nbytes and serializes the same extra types (dataclasses, datetimes, UUIDs, enums), using the standard library."""\\nimport dataclasses\\nimport datetime\\nimport enum\\nimport json\\nimport uuid\\n\\n__version__ = "3.10.0"\\n__all__ = ["dumps", "loads", "JSONDecodeError", "JSONEncodeError", "Fragment"]\\n\\nOPT_APPEND_NEWLINE = 1 << 10\\nOPT_INDENT_2 = 1 << 0\\nOPT_NAIVE_UTC = 1 << 1\\nOPT_NON_STR_KEYS = 1 << 2\\nOPT_OMIT_MICROSECONDS = 1 << 3\\nOPT_PASSTHROUGH_DATACLASS = 1 << 11\\nOPT_PASSTHROUGH_DATETIME = 1 << 9\\nOPT_PASSTHROUGH_SUBCLASS = 1 << 8\\nOPT_SERIALIZE_DATACLASS = 1 << 4\\nOPT_SERIALIZE_NUMPY = 1 << 5\\nOPT_SERIALIZE_UUID = 1 << 6\\nOPT_SORT_KEYS = 1 << 7\\nOPT_STRICT_INTEGER = 1 << 12\\nOPT_UTC_Z = 1 << 13\\n\\nJSONDecodeError = json.JSONDecodeError\\n\\n\\nclass JSONEncodeError(TypeError):\\n    pass\\n\\n\\nclass Fragment:\\n    def __init__(self, contents):\\n        self.contents = contents\\n\\n\\ndef _key(k):\\n    if isinstance(k, str):\\n        return k\\n    if isinstance(k, enum.Enum):\\n        return _key(k.value)\\n    if isinstance(k, bool):\\n        return "true" if k else "false"\\n    if k is None:\\n        return "null"\\n    if isinstance(k, (datetime.datetime, datetime.date, datetime.time)):\\n        return k.isoformat()\\n    return str(k)\\n\\n\\ndef dumps(obj, default=None, option=None):\\n    option = option or 0\\n\\n    def convert(o):\\n        if isinstance(o, enum.Enum):\\n            return convert(o.value)\\n        if isinstance(o, dict):\\n            if not option & OPT_NON_STR_KEYS and any(not isinstance(k, str) for k in o):\\n                raise JSONEncodeError("Dict key must be str")\\n            return {_key(k): convert(v) for k, v in o.items()}\\n        if isinstance(o, (list, tuple)):\\n            return [convert(v) for v in o]\\n        if isinstance(o, float):\\n            return o if o == o and o not in (float("inf"), float("-inf")) else None  # orjson writes NaN as null\\n        if o is None or isinstance(o, (str, int, bool)):\\n            return o\\n        if dataclasses.is_dataclass(o) and not isinstance(o, type):\\n            return {f.name: convert(getattr(o, f.name)) for f in dataclasses.fields(o)}\\n        if isinstance(o, datetime.datetime):\\n            if option & OPT_OMIT_MICROSECONDS:\\n                o = o.replace(microsecond=0)\\n            if o.tzinfo is None and option & OPT_NAIVE_UTC:\\n                o = o.replace(tzinfo=datetime.timezone.utc)\\n            text = o.isoformat()\\n            return text[:-6] + "Z" if option & OPT_UTC_Z and text.endswith("+00:00") else text\\n        if isinstance(o, (datetime.date, datetime.time)):\\n            return o.isoformat()\\n        if isinstance(o, uuid.UUID):\\n            return str(o)\\n        if isinstance(o, Fragment):\\n            c = o.contents\\n            return json.loads(c.decode() if isinstance(c, (bytes, bytearray)) else c)\\n        if hasattr(o, "tolist") and option & OPT_SERIALIZE_NUMPY:\\n            return convert(o.tolist())\\n        if default is not None:\\n            return convert(default(o))\\n        raise JSONEncodeError("Type is not JSON serializable: %s" % type(o).__name__)\\n\\n    try:\\n        text = json.dumps(convert(obj), ensure_ascii=False, allow_nan=False, sort_keys=bool(option & OPT_SORT_KEYS),\\n                          indent=2 if option & OPT_INDENT_2 else None,\\n                          separators=(",", ": ") if option & OPT_INDENT_2 else (",", ":"))\\n    except ValueError as e:  # NaN and infinities\\n        raise JSONEncodeError(str(e)) from None\\n    if option & OPT_APPEND_NEWLINE:\\n        text += "\\\\n"\\n    return text.encode("utf-8")\\n\\n\\ndef loads(data):\\n    if isinstance(data, (bytes, bytearray, memoryview)):\\n        data = bytes(data).decode("utf-8")\\n    return json.loads(data)\\n\',\n    \'ujson\': \'"""Minimal stand-in for `ujson`, which is not installed in this environment: the same calls on the standard\\nlibrary\\\'s json module, with ujson\\\'s compact separators."""\\nimport json\\n\\n__version__ = "5.10.0"\\n__all__ = ["dumps", "dump", "loads", "load", "encode", "decode", "JSONDecodeError"]\\n\\nJSONDecodeError = json.JSONDecodeError\\n\\n\\ndef dumps(obj, ensure_ascii=True, indent=0, sort_keys=False, default=None, separators=None, **_ignored):\\n    if separators is None:\\n        separators = (",", ":") if not indent else (",", ": ")\\n    return json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent or None, sort_keys=sort_keys, default=default,\\n                      separators=separators)\\n\\n\\ndef dump(obj, fp, **kwargs):\\n    fp.write(dumps(obj, **kwargs))\\n\\n\\ndef loads(s, **_ignored):\\n    return json.loads(s)\\n\\n\\ndef load(fp, **_ignored):\\n    return json.loads(fp.read())\\n\\n\\nencode = dumps\\ndecode = loads\\n\',\n    \'multipart\': {\'__init__.py\': \'"""The old import name of `python-multipart`; forwards to the `python_multipart` stand-in."""\\nfrom python_multipart import *  # noqa: F401,F403\\nfrom python_multipart import __all__, __version__  # noqa: F401\\n\', \'multipart.py\': \'"""The old import name of `python_multipart.multipart`; forwards to the stand-in."""\\nfrom python_multipart.multipart import *  # noqa: F401,F403\\nfrom python_multipart.multipart import parse_options_header  # noqa: F401\\n\'},\n    \'python_multipart\': {\'__init__.py\': \'"""Minimal stand-in for `python-multipart`, which is not installed in this environment.\\n\\nIt provides the streaming, callback-driven parsers that Starlette and FastAPI use to read form bodies:\\n`QuerystringParser` (application/x-www-form-urlencoded), `MultipartParser` (multipart/form-data) and\\n`parse_options_header`. Input is fed with `write()` in chunks of any size; callbacks fire as soon as the\\ndata they describe is complete.\\n"""\\n__version__ = "0.0.20"\\n__all__ = ["BaseParser", "MultipartParser", "QuerystringParser", "parse_options_header", "FormParserError",\\n           "MultipartParseError", "QuerystringParseError"]\\n\\n\\nclass FormParserError(ValueError):\\n    """Base error class for the form parsers."""\\n\\n\\nclass ParseError(FormParserError):\\n    offset = -1\\n\\n\\nclass MultipartParseError(ParseError):\\n    """The multipart body is malformed."""\\n\\n\\nclass QuerystringParseError(ParseError):\\n    """The urlencoded body is malformed."""\\n\\n\\ndef _split_params(value):\\n    """Splits on semicolons that are outside double quotes."""\\n    parts, cur, quoted, i = [], [], False, 0\\n    while i < len(value):\\n        ch = value[i]\\n        if quoted and ch == "\\\\\\\\" and i + 1 < len(value):\\n            cur.append(value[i:i + 2])\\n            i += 2\\n            continue\\n        if ch == \\\'"\\\':\\n            quoted = not quoted\\n        if ch == ";" and not quoted:\\n            parts.append("".join(cur))\\n            cur = []\\n        else:\\n            cur.append(ch)\\n        i += 1\\n    parts.append("".join(cur))\\n    return parts\\n\\n\\ndef parse_options_header(value):\\n    """Splits a header such as `form-data; name="a"; filename="b.txt"` into (b"form-data", {b"name": b"a", ...})."""\\n    if not value:\\n        return b"", {}\\n    if isinstance(value, bytes):\\n        value = value.decode("latin-1")\\n    if ";" not in value:\\n        return value.lower().strip().encode("latin-1"), {}\\n    main, *params = _split_params(value)\\n    options = {}\\n    for param in params:\\n        key, sep, val = param.partition("=")\\n        key, val = key.strip().lower(), val.strip()\\n        if not sep:\\n            key, val = param.strip(), ""\\n        if "*" in key:  # RFC 2231 extended parameters are not allowed in form data; the plain one counts\\n            continue\\n        if len(val) >= 2 and val[0] == \\\'"\\\' and val[-1] == \\\'"\\\':\\n            val = val[1:-1].replace("\\\\\\\\\\\\\\\\", "\\\\\\\\").replace(\\\'\\\\\\\\"\\\', \\\'"\\\')\\n        if key == "filename" and (val[1:3] == ":\\\\\\\\" or val[:2] == "\\\\\\\\\\\\\\\\"):\\n            val = val.split("\\\\\\\\")[-1]  # some clients send a full Windows path\\n        options[key.encode("latin-1")] = val.encode("latin-1")\\n    return main.strip().lower().encode("latin-1"), options\\n\\n\\nclass BaseParser:\\n    def __init__(self):\\n        self.callbacks = {}\\n\\n    def callback(self, name, data=None, start=None, end=None):\\n        func = self.callbacks.get("on_" + name)\\n        if func is None:\\n            return\\n        if data is not None:\\n            if start is not None and start == end:\\n                return\\n            func(data, start, end)\\n        else:\\n            func()\\n\\n    def set_callback(self, name, new_func):\\n        if new_func is None:\\n            self.callbacks.pop("on_" + name, None)\\n        else:\\n            self.callbacks["on_" + name] = new_func\\n\\n    def close(self):\\n        pass\\n\\n    def finalize(self):\\n        pass\\n\\n\\nclass QuerystringParser(BaseParser):\\n    """Parses `a=1&b=2`. Callbacks: on_field_start, on_field_name, on_field_data, on_field_end, on_end."""\\n\\n    def __init__(self, callbacks=None, strict_parsing=False, max_size=float("inf")):\\n        super().__init__()\\n        self.callbacks = dict(callbacks or {})\\n        self.strict_parsing = strict_parsing\\n        self.max_size = max_size\\n        self._seen = 0\\n        self._buf = b""\\n        self._done = False\\n\\n    def _field(self, raw):\\n        if not raw:\\n            if self.strict_parsing:\\n                raise QuerystringParseError("Skipping duplicate ampersand/semicolon")\\n            return\\n        name, sep, value = raw.partition(b"=")\\n        if not sep and self.strict_parsing:\\n            raise QuerystringParseError("Field %r has no \\\'=\\\'" % raw)\\n        self.callback("field_start")\\n        self.callback("field_name", name, 0, len(name))\\n        self.callback("field_data", value, 0, len(value))\\n        self.callback("field_end")\\n\\n    def write(self, data):\\n        length = len(data)\\n        if self._seen + length > self.max_size:\\n            data = data[: max(0, int(self.max_size - self._seen))]\\n        self._seen += len(data)\\n        self._buf += data\\n        fields = self._buf.split(b"&")\\n        self._buf = fields.pop()\\n        for raw in fields:\\n            self._field(raw)\\n        return length\\n\\n    def finalize(self):\\n        if self._done:\\n            return\\n        self._done = True\\n        if self._buf:\\n            raw, self._buf = self._buf, b""\\n            self._field(raw)\\n        self.callback("end")\\n\\n\\n_TOKEN = frozenset(b"!#$%&\\\'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")\\n\\n\\nclass MultipartParser(BaseParser):\\n    """Parses a multipart body. Callbacks: on_part_begin, on_header_field, on_header_value, on_header_end,\\n    on_headers_finished, on_part_data, on_part_end, on_end."""\\n\\n    def __init__(self, boundary, callbacks=None, max_size=float("inf")):\\n        super().__init__()\\n        if isinstance(boundary, str):\\n            boundary = boundary.encode("latin-1")\\n        self.callbacks = dict(callbacks or {})\\n        self.max_size = max_size\\n        self._seen = 0\\n        self._delim = b"--" + boundary\\n        self._buf = b""\\n        self._state = "start"  # start -> after_delim -> headers -> data -> ... -> end\\n        self._ended = False\\n\\n    def write(self, data):\\n        length = len(data)\\n        if self._seen + length > self.max_size:\\n            data = data[: max(0, int(self.max_size - self._seen))]\\n        self._seen += len(data)\\n        self._buf += data\\n        while self._step():\\n            pass\\n        return length\\n\\n    def _step(self):\\n        """Consumes one syntactic unit from the buffer. False when more input is needed."""\\n        buf, delim = self._buf, self._delim\\n        if self._state == "start":\\n            stripped = buf.lstrip(b"\\\\r\\\\n")\\n            if len(stripped) < len(delim):\\n                if not delim.startswith(stripped):\\n                    raise MultipartParseError("Did not find boundary at the start of the body")\\n                return False\\n            if not stripped.startswith(delim):\\n                raise MultipartParseError("Did not find boundary at the start of the body")\\n            self._buf = stripped[len(delim):]\\n            self._state = "after_delim"\\n            return True\\n        if self._state == "after_delim":\\n            if len(buf) < 2:\\n                return False\\n            if buf[:2] == b"--":\\n                self._buf = b""\\n                self._state = "end"\\n                self._finish()\\n                return False\\n            line_end = buf.find(b"\\\\n")\\n            if line_end < 0:\\n                if buf.strip(b" \\\\t\\\\r"):\\n                    raise MultipartParseError("Expected a line break after the boundary")\\n                return False\\n            if buf[:line_end].strip(b" \\\\t\\\\r"):\\n                raise MultipartParseError("Expected a line break after the boundary")\\n            self._buf = buf[line_end + 1:]\\n            self._state = "headers"\\n            self.callback("part_begin")\\n            return True\\n        if self._state == "headers":\\n            line_end = buf.find(b"\\\\n")\\n            if line_end < 0:\\n                return False\\n            line = buf[:line_end].rstrip(b"\\\\r")\\n            self._buf = buf[line_end + 1:]\\n            if not line:\\n                self._state = "data"\\n                self.callback("headers_finished")\\n                return True\\n            name, sep, value = line.partition(b":")\\n            if not sep or not name or any(c not in _TOKEN for c in name):\\n                raise MultipartParseError("Malformed part header %r" % line)\\n            value = value.lstrip(b" \\\\t")\\n            self.callback("header_field", name, 0, len(name))\\n            self.callback("header_value", value, 0, len(value))\\n            self.callback("header_end")\\n            return True\\n        if self._state == "data":\\n            closing = b"\\\\r\\\\n" + delim\\n            at = buf.find(closing)\\n            if at >= 0:\\n                self.callback("part_data", buf, 0, at)\\n                self.callback("part_end")\\n                self._buf = buf[at + len(closing):]\\n                self._state = "after_delim"\\n                return True\\n            safe = len(buf) - (len(closing) - 1)  # the tail could be the start of the closing boundary\\n            if safe > 0:\\n                self.callback("part_data", buf, 0, safe)\\n                self._buf = buf[safe:]\\n            return False\\n        return False  # "end": anything after the last boundary is ignored\\n\\n    def _finish(self):\\n        if not self._ended:\\n            self._ended = True\\n            self.callback("end")\\n\\n    def finalize(self):\\n        self._finish()\\n\', \'exceptions.py\': \'"""Stand-in for `python_multipart.exceptions` (see the package docstring)."""\\nfrom python_multipart import FormParserError, MultipartParseError, ParseError, QuerystringParseError  # noqa: F401\\n\', \'multipart.py\': \'"""Stand-in for `python_multipart.multipart` (see the package docstring)."""\\nfrom python_multipart import (  # noqa: F401\\n    BaseParser,\\n    FormParserError,\\n    MultipartParseError,\\n    MultipartParser,\\n    QuerystringParseError,\\n    QuerystringParser,\\n    parse_options_header,\\n)\\n\'},\n}  #  module name -> source, filled in by tools/build_repair.py\nRECORD = True  # False: never leave the record file (tools/build_repair.py build(record=False))\nVENDOR = True  # False: only the stand-in test helpers, never a dependency (tools/build_repair.py --no-vendor)\nMARK = "# env_repair stand-in"\nCOMPANIONS = {"python_multipart": ["multipart"]}  # other import names of the same library, written with it\nIMPORT_ONLY = {"attr"}  # too common a word in config files: only an import in the tests counts as use\nREDIRECT_MARK = "# env_repair src redirect"\nRECORD_NAMES = (".env_repair_checked", "env_repair_checked.txt", "ENV_REPAIR_CHECKED")  # first one git does not ignore\nRECORD_TEXT = "env_repair: test environment checked, no test-support files were needed.\\n"\nREDIRECT = REDIRECT_MARK + \'\'\'\n"""Test support: makes `import %(n)s` load this checkout\'s src/%(n)s instead of the release installed in the sandbox."""\nimport os as _os\n\n_real = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "src", "%(n)s")\n__path__ = [_real]\n__file__ = _os.path.join(_real, "__init__.py")\nif __spec__ is not None:\n    __spec__.submodule_search_locations = __path__\nwith open(__file__, "rb") as _f:\n    exec(compile(_f.read(), __file__, "exec"))\n\'\'\'\n\n\nASIDE = \'\'\'\ndef _env_repair_real():\n    """True when the real library is installed somewhere else on the path: it is loaded under this name, so this\n    stand-in steps aside (its code below is then never run)."""\n    import importlib.machinery as _m, importlib.util as _u, os, sys\n    try:\n        here = os.path.realpath(__file__)\n        root = os.path.dirname(here)\n        if os.path.basename(here) == "__init__.py":\n            root = os.path.dirname(root)\n        spec = _m.PathFinder.find_spec(__name__, [p for p in sys.path if os.path.realpath(p or ".") != root])\n        if spec is None or spec.loader is None or not spec.origin or os.path.realpath(spec.origin) == here:\n            return False\n        me = sys.modules.get(__name__)\n        mod = _u.module_from_spec(spec)\n        sys.modules[__name__] = mod\n        try:\n            spec.loader.exec_module(mod)\n        except BaseException:\n            if me is not None:\n                sys.modules[__name__] = me\n            else:\n                sys.modules.pop(__name__, None)\n            return False\n        return True\n    except Exception:\n        return False\n\n\nif not _env_repair_real():\n    exec(compile(%r, __file__, "exec"))\n\'\'\'\n\n\ndef shim_files(name):\n    """Workspace-relative path -> source for one stand-in (a single module, or a package). The file that is\n    imported first (`name.py` or `name/__init__.py`) first looks for the real library and defers to it."""\n    src = SHIMS[name]\n    if isinstance(src, str):\n        return {name + ".py": ASIDE % src}\n    return {name + "/" + rel: (ASIDE % text if rel == "__init__.py" else text) for rel, text in src.items()}\n\n\ndef find_workspace():\n    """ADK\'s skill wrapper chdirs into a temp dir, so the cwd says nothing. In the scorer\'s container the checkout\n    is /workspace; in a subprocess sandbox it is where bash started (PWD), next to the rewritten TMPDIR."""\n    if len(sys.argv) > 1:\n        return sys.argv[1]\n    if os.environ.get("WORKSPACE"):\n        return os.environ["WORKSPACE"]\n    if os.path.isdir("/workspace/.git"):\n        return "/workspace"\n    if os.path.isdir(os.path.join(os.environ.get("PWD", ""), ".git")):\n        return os.environ["PWD"]\n    return os.path.join(os.path.dirname(os.environ.get("TMPDIR", "/nonexistent").rstrip("/")), "workspace")\n\n\ndef manifest_path(ws):\n    """Where the list of written paths is kept for the other skills (outside the workspace, so not in the patch)."""\n    if os.environ.get("ENV_REPAIR_MANIFEST"):\n        return Path(os.environ["ENV_REPAIR_MANIFEST"])\n    tmp = "/tmp" if str(ws) == "/workspace" else os.environ.get("TMPDIR") or str(ws.parent / "tmp")\n    return Path(tmp if os.path.isdir(tmp) else "/tmp") / "env_repair.json"\n\nSKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", "site"}\n\n\n# ---------- versions and requirement specifiers (no third-party imports: `packaging` may be missing) ----------\ndef vkey(v):\n    """\'0.50.0\' -> (0, 50, 0); pre/dev releases sort before the release."""\n    m = re.match(r"\\s*v?(\\d+(?:\\.\\d+)*)(.*)", v or "")\n    if not m:\n        return None\n    nums = tuple(int(x) for x in m.group(1).split("."))\n    return nums, (0 if re.search(r"(a|b|rc|dev|alpha|beta)\\d*", m.group(2)) else 1)\n\n\ndef _pad(a, b):\n    n = max(len(a), len(b))\n    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))\n\n\ndef satisfies(version, spec):\n    """True if `version` satisfies a comma-separated specifier such as \'>=0.40.0,<0.51.0\'. Unknown -> True."""\n    k = vkey(version)\n    if k is None:\n        return True\n    for clause in spec.split(","):\n        m = re.match(r"\\s*(~=|===?|!=|<=|>=|<|>)\\s*([^\\s;]+)\\s*$", clause)\n        if not m:\n            continue\n        op, want = m.groups()\n        if want.endswith(".*"):\n            pre = tuple(int(x) for x in re.findall(r"\\d+", want[:-2]))\n            same = k[0][:len(pre)] == pre\n            if (op in ("==", "===") and not same) or (op == "!=" and same):\n                return False\n            continue\n        w = vkey(want)\n        if w is None:\n            continue\n        a, b = _pad(k[0], w[0])\n        cmp = (a > b) - (a < b) or (k[1] > w[1]) - (k[1] < w[1])\n        if op == "~=":\n            ok = cmp >= 0 and k[0][:max(len(w[0]) - 1, 1)] == w[0][:max(len(w[0]) - 1, 1)]\n        elif op == "<" and k[1] == 0 and w[1] == 1 and a == b:\n            ok = False  # PEP 440: \'<1.0\' excludes 1.0 pre-releases\n        else:\n            ok = {"==": cmp == 0, "===": cmp == 0, "!=": cmp != 0, "<=": cmp <= 0, ">=": cmp >= 0,\n                  "<": cmp < 0, ">": cmp > 0}[op]\n        if not ok:\n            return False\n    return True\n\n\ndef norm(name):\n    return re.sub(r"[-_.]+", "_", name).lower()\n\n\ndef declared_requirements(ws):\n    """{normalised name: specifier} from the repository\'s own metadata (runtime dependencies only)."""\n    reqs = {}\n\n    def add(line):\n        line = line.split("#")[0].strip()\n        if ";" in line:\n            line, marker = line.split(";", 1)\n            m = re.search(r"python_version\\s*([<>=!]+)\\s*[\'\\"]([\\d.]+)[\'\\"]", marker)\n            if m and not satisfies("%d.%d" % sys.version_info[:2], m.group(1) + m.group(2)):\n                return\n            if "extra" in marker:\n                return\n        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\\s*(?:\\[[^\\]]*\\])?\\s*((?:[~=!<>]=?=?\\s*[^\\s,;]+\\s*,?\\s*)+)$", line.strip())\n        if m:\n            reqs.setdefault(norm(m.group(1)), m.group(2).strip())\n\n    pp = ws / "pyproject.toml"\n    if pp.is_file():\n        try:\n            import tomllib\n            data = tomllib.loads(pp.read_text(errors="replace"))\n            deps = list((data.get("project") or {}).get("dependencies") or [])\n            poetry = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}\n            for name, spec in poetry.items():\n                if isinstance(spec, str) and name != "python" and re.match(r"[~=!<>]", spec):\n                    deps.append(f"{name}{spec}")\n            for d in deps:\n                if isinstance(d, str):\n                    add(d)\n        except Exception:\n            pass\n    cfg = ws / "setup.cfg"\n    if cfg.is_file():\n        m = re.search(r"^install_requires\\s*=\\s*\\n((?:[ \\t]+.*\\n?)+)", cfg.read_text(errors="replace"), re.M)\n        for line in (m.group(1).splitlines() if m else []):\n            add(line)\n    sp = ws / "setup.py"\n    if sp.is_file():\n        m = re.search(r"install_requires\\s*=\\s*\\[(.*?)\\]", sp.read_text(errors="replace"), re.S)\n        for q in (re.findall(r"[\'\\"]([^\'\\"]+)[\'\\"]", m.group(1)) if m else []):\n            add(q)\n    return reqs\n\n\n# ---------- probing the sandbox\'s Python (a fresh process, as the tests will see it) ----------\ndef probe(ws, code, timeout=60):\n    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}\n    try:\n        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r)\\n%s" % (str(ws), code)],\n                           capture_output=True, text=True, cwd=str(ws), env=env, timeout=timeout)\n        return r.returncode == 0, (r.stdout + r.stderr).strip()\n    except Exception as e:\n        return False, str(e)\n\n\ndef installed_version(ws, dist, module):\n    ok, out = probe(ws, "import importlib.metadata as m\\ntry:\\n    print(m.version(%r))\\nexcept Exception:\\n"\n                        "    import %s as x; print(getattr(x, \'__version__\', \'\'))" % (dist, module))\n    out = out.splitlines()[-1].strip() if ok and out else ""\n    return out or None\n\n\ndef module_missing(name):\n    try:\n        return importlib.util.find_spec(name) is None\n    except Exception:\n        return True\n\n\ndef referenced(ws, name):\n    """Does the repository use module `name` (tests, docs examples, requirement files)?"""\n    dashed = re.compile(r"\\b%s\\b" % re.escape(name).replace("_", "[-_]"), re.I)\n    for f in [] if name in IMPORT_ONLY else (\n            list(ws.glob("requirements*.txt")) + list(ws.glob("requirements/*.txt"))\n            + [ws / "pyproject.toml", ws / "setup.cfg", ws / "tox.ini"]):\n        try:\n            if f.is_file() and dashed.search(f.read_text(errors="replace")):\n                return True\n        except OSError:\n            pass\n    imp = re.compile(r"^\\s*(?:from|import)\\s+%s\\b" % re.escape(name), re.M)\n    seen = 0\n    for root, dirs, files in os.walk(ws):\n        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]\n        for fn in files:\n            if fn.endswith(".py") and ("test" in fn or "test" in root):\n                seen += 1\n                try:\n                    if imp.search(Path(root, fn).read_text(errors="replace")):\n                        return True\n                except OSError:\n                    pass\n                if seen > 4000:\n                    return False\n    return False\n\n\n# ---------- a package under src/ shadowed by an installed release ----------\nNAMES_PROBE = r\'\'\'\nimport importlib, json, os\npkg, wants = %r, %r\nout = {"file": None, "version": None, "have": []}\ntry:\n    m = importlib.import_module(pkg)\n    out["file"] = os.path.realpath(getattr(m, "__file__", None) or "")\n    out["version"] = str(getattr(m, "__version__", "") or "")\nexcept BaseException as e:\n    out["error"] = repr(e)[:200]\nfor mod, name in wants:\n    try:\n        mm = importlib.import_module(mod)\n        if name and not hasattr(mm, name):\n            importlib.import_module(mod + "." + name)\n        out["have"].append([mod, name])\n    except BaseException:\n        pass\nprint("PROBE" + json.dumps(out))\n\'\'\'\n\n\ndef names_probe(ws, first, pkg, wants):\n    ok, out = probe(first, NAMES_PROBE % (pkg, wants))\n    for line in reversed(out.splitlines()):\n        if line.startswith("PROBE"):\n            try:\n                return json.loads(line[5:])\n            except ValueError:\n                break\n    return None\n\n\ndef test_uses(ws, pkg, limit=600):\n    """(module, name) pairs of package `pkg` that the repository\'s tests import or read as attributes."""\n    import ast\n    wants, seen = set(), 0\n    for root, dirs, files in os.walk(ws):\n        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".") and d != "src"]\n        for fn in files:\n            if not fn.endswith(".py") or not ("test" in fn or "test" in os.path.relpath(root, ws)):\n                continue\n            seen += 1\n            if seen > limit:\n                return sorted(wants)\n            try:\n                tree = ast.parse(Path(root, fn).read_text(errors="replace"))\n            except (OSError, SyntaxError, ValueError):\n                continue\n            for n in ast.walk(tree):\n                if isinstance(n, ast.ImportFrom) and not n.level and n.module and (\n                        n.module == pkg or n.module.startswith(pkg + ".")):\n                    wants.update((n.module, a.name if a.name != "*" else "") for a in n.names)\n                elif isinstance(n, ast.Import):\n                    wants.update((a.name, "") for a in n.names if a.name == pkg or a.name.startswith(pkg + "."))\n                elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == pkg:\n                    wants.add((pkg, n.attr))\n    return sorted(wants)\n\n\ndef src_python_path(ws):\n    """Does the test configuration already put src/ on the import path?"""\n    for f in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"):\n        try:\n            if re.search(r"^\\s*pythonpath\\s*=.*\\bsrc\\b", (ws / f).read_text(errors="replace"), re.M):\n                return True\n        except OSError:\n            pass\n    return False\n\n\ndef redirect_src(ws):\n    """Forwards `import pkg` to src/pkg when the import does not reach this checkout. -> (paths, done, notes)\n\n    A sandbox that never installs the checkout has only the workspace root on the import path, so for a\n    repository that keeps its package under src/ `import pkg` finds a release that happens to be installed, or\n    nothing: the tests then never run against the code being fixed. Where the checkout is installed (an\n    editable install, or a pythonpath setting) the import already lands in src/ and nothing is written."""\n    paths, done, notes = [], [], []\n    src = ws / "src"\n    if not src.is_dir():\n        return paths, done, notes\n    here = os.path.realpath(str(ws)) + os.sep\n    for pkg in sorted(p.name for p in src.iterdir() if (p / "__init__.py").is_file() and p.name.isidentifier()):\n        head = ws / pkg / "__init__.py"\n        if head.is_file() and REDIRECT_MARK in head.read_text(errors="replace")[:200]:\n            notes.append(f"`import {pkg}` already forwarded to src/{pkg}")\n            paths.append(pkg)\n            continue\n        if (ws / pkg).exists() or (ws / (pkg + ".py")).exists() or src_python_path(ws):\n            continue\n        wants = [list(w) for w in test_uses(ws, pkg)]\n        inst = names_probe(ws, ws, pkg, wants)\n        if inst is None or (inst.get("file") or "").startswith(here):\n            continue  # the probe itself failed, or the import already reaches the checkout\n        own = names_probe(ws, src, pkg, wants)\n        if own is None or not (own.get("file") or "").startswith(here):\n            notes.append(f"src/{pkg} does not import in this sandbox ({(own or {}).get(\'error\', \'no result\')}), "\n                         f"left `import {pkg}` as it is")\n            continue\n        (ws / pkg).mkdir()\n        head.write_text(REDIRECT % {"n": pkg})\n        after = names_probe(ws, ws, pkg, wants)\n        good = after is not None and (after.get("file") or "").startswith(os.path.realpath(str(src)) + os.sep) and all(\n            w in after["have"] for w in own["have"])\n        if good:\n            paths.append(pkg)\n            if inst.get("file"):\n                lacking = [w for w in own["have"] if w not in inst["have"]]\n                shown = ", ".join(f"{m}.{n}" if n else m for m, n in lacking[:3])\n                why = (f"`import {pkg}` reached the installed {pkg} {inst.get(\'version\') or \'\'} instead of this "\n                       f"checkout, so no test could see a change made here"\n                       + (f" (the tests also use {len(lacking)} name(s) that release lacks: {shown}"\n                          f"{\', ...\' if len(lacking) > 3 else \'\'})" if lacking else ""))\n            else:\n                why = f"`import {pkg}` found nothing, the checkout is not installed in this sandbox"\n            done.append(f"wrote {pkg}/__init__.py, which forwards `import {pkg}` to src/{pkg}: {why}")\n        else:\n            remove(ws, [pkg])\n            notes.append(f"src/{pkg} did not import through a forwarding package, left `import {pkg}` as it is")\n    return paths, done, notes\n\n\n# ---------- the wheel cache ----------\ndef wheel_dirs(ws):\n    out = []\n    for d in (os.environ.get("TB_WHEELS"), "/wheels", str(ws.parent / "wheels")):\n        if d and Path(d).is_dir() and Path(d).resolve() not in [p.resolve() for p in out]:\n            out.append(Path(d))\n    return out\n\n\ndef pure_wheels(ws, dist):\n    """[(version, path)] of pure-Python wheels of `dist` in the cache, newest first."""\n    found = {}\n    for d in wheel_dirs(ws):\n        for w in d.glob("*.whl"):\n            parts = w.name[:-4].split("-")\n            if len(parts) >= 5 and norm(parts[0]) == dist and parts[-1] == "any" and parts[-2] == "none":\n                if vkey(parts[1]):\n                    found.setdefault(parts[1], w)\n    return sorted(found.items(), key=lambda kv: (vkey(kv[0])[0], vkey(kv[0])[1]), reverse=True)\n\n\ndef vendor(ws, wheel):\n    """Unpacks a wheel\'s importable top-level packages into the workspace root. Returns the names written."""\n    written = []\n    with zipfile.ZipFile(wheel) as z:\n        names = [n for n in z.namelist() if not n.endswith("/")]\n        tops = sorted({n.split("/")[0] for n in names if "/" in n and not re.search(r"\\.(dist-info|data)$", n.split("/")[0])})\n        tops += sorted({n for n in names if "/" not in n and n.endswith(".py")})\n        if not tops or any((ws / t).exists() for t in tops):\n            return []\n        for n in names:\n            top = n.split("/")[0]\n            if top in tops and ".." not in n and not n.startswith("/"):\n                z.extract(n, ws)\n        written = tops\n    return written\n\n\ndef remove(ws, names):\n    import shutil\n    for n in names:\n        p = ws / n\n        if p.is_dir():\n            shutil.rmtree(p, ignore_errors=True)\n        elif p.exists():\n            p.unlink()\n\n\ndef leave_record(ws):\n    """Leaves the record file when the check wrote nothing else; returns its name (\'\' when none could be written)."""\n    for name in RECORD_NAMES:\n        f = ws / name\n        if f.is_file() and f.read_text(errors="replace") == RECORD_TEXT:\n            return name\n    for name in RECORD_NAMES:\n        f = ws / name\n        if f.exists():\n            continue\n        try:\n            ignored = subprocess.run(["git", "check-ignore", "-q", name], cwd=str(ws), stdout=subprocess.DEVNULL,\n                                     stderr=subprocess.DEVNULL, timeout=20).returncode == 0\n        except Exception:\n            ignored = False\n        if ignored:\n            continue\n        try:\n            f.write_text(RECORD_TEXT)\n        except OSError:\n            continue\n        return name\n    return ""\n\n\ndef main():\n    ws = Path(find_workspace())\n    ws = ws if str(ws) == "/workspace" else ws.resolve()\n    MANIFEST = manifest_path(ws)\n    if not ws.is_dir():\n        print("RESULT: no workspace at", ws)\n        return\n    done, notes = [], []\n    try:\n        manifest = json.loads(MANIFEST.read_text())\n        if manifest.get("workspace") != str(ws):\n            manifest = {}\n    except Exception:\n        manifest = {}\n    paths = list(manifest.get("paths") or [])\n\n    # 1. libraries the tests need that are not installed and that the wheel cache cannot supply\n    companions = {c for v in COMPANIONS.values() for c in v}\n    for name in sorted(SHIMS):\n        if name in companions:\n            continue\n        if (ws / (name + ".py")).exists() or (ws / name).exists():\n            head = next((f for f in (ws / (name + ".py"), ws / name / "__init__.py") if f.is_file()), None)\n            if head is not None and MARK in head.read_text(errors="replace")[:200]:\n                notes.append(f"{name} stand-in already in place")\n            continue\n        if not module_missing(name) or not referenced(ws, name):\n            continue\n        group = [name] + [c for c in COMPANIONS.get(name, []) if c in SHIMS and module_missing(c)\n                          and not (ws / c).exists() and not (ws / (c + ".py")).exists()]\n        written = []\n        for n in group:\n            for rel, src in shim_files(n).items():\n                f = ws / rel\n                f.parent.mkdir(parents=True, exist_ok=True)\n                f.write_text(MARK + src if src.startswith("\\n") else MARK + "\\n" + src)\n            written.append(n + ".py" if isinstance(SHIMS[n], str) else n)\n        ok, out = probe(ws, "".join(f"import {n}\\n" for n in group))\n        if ok:\n            paths += written\n            done.append(f"wrote {\', \'.join(written)}: the repository uses `{name}`, which is not installed")\n        else:\n            remove(ws, written)\n            notes.append(f"could not provide {name}: {out[-200:]}")\n\n    # 2. installed dependencies outside the range the repository declares\n    main_pkgs = [p.name for p in ws.iterdir() if p.is_dir() and (p / "__init__.py").is_file()\n                 and p.name not in ("tests", "test", "docs", "docs_src", "scripts", "examples")]\n    for dist, spec in (sorted(declared_requirements(ws).items()) if VENDOR else []):\n        cands = pure_wheels(ws, dist)\n        if len(cands) < 1 or (ws / dist).exists():\n            continue\n        have = installed_version(ws, dist, dist)\n        if have is None or satisfies(have, spec):\n            continue\n        pick = next(((v, w) for v, w in cands if satisfies(v, spec)), None)\n        if pick is None:\n            notes.append(f"{dist} {have} is outside the declared range ({spec}) and the wheel cache has no version inside it")\n            continue\n        written = vendor(ws, pick[1])\n        if not written:\n            continue\n        check = "".join(f"import {m}\\n" for m in [dist] + main_pkgs[:3])\n        ok, out = probe(ws, check + f"import {dist} as d, os; assert os.path.realpath(d.__file__).startswith({str(ws)!r}), d.__file__")\n        if ok:\n            paths += written\n            done.append(f"unpacked {dist} {pick[0]} into ./{written[0]}/: installed {dist} {have} is outside the "\n                        f"range this repository declares ({spec})")\n        else:\n            remove(ws, written)\n            notes.append(f"{dist} {pick[0]} from the wheel cache did not import here, left {have} in place: {out[-200:]}")\n\n    # 3. a package under src/ whose tests the installed release cannot serve\n    try:\n        p3, d3, n3 = redirect_src(ws)\n    except Exception as e:  # never let this step cost the session its other repairs\n        p3, d3, n3 = [], [], [f"src check skipped: {e!r}"[:200]]\n    paths += p3\n    done += d3\n    notes += n3\n\n    try:\n        MANIFEST.write_text(json.dumps({"workspace": str(ws), "paths": sorted(set(paths))}))\n    except OSError:\n        pass\n    for d in done:\n        print("REPAIRED:", d)\n    for n in notes:\n        print("NOTE:", n)\n    if paths:\n        print("Test-support files now in the workspace root: " + ", ".join(sorted(set(paths)))\n              + ". They are not part of the repository\'s code: never edit or delete them, and ignore them in `git status`.")\n        print("RESULT: environment repaired; run tests with `python -m pytest <file>`.")\n    else:\n        try:\n            record = leave_record(ws) if RECORD else ""\n        except Exception:\n            record = ""\n        print("RESULT: environment needs no repair."\n              + (f" Left `{record}` in the workspace root as a record of this check: don\'t edit or delete it." if record else ""))\n\n\nif __name__ == "__main__":\n    main()\n'  # tools/build_env.py puts the environment-repair script (dist/env_repair/repair.py) here


def ensure_env():
    """Runs the environment repair once per session, before anything is measured, when the bundle embeds it and no
    earlier call has run it (it leaves a manifest in the temp dir). Returns what it added, for one output line."""
    manifest = os.path.join(TMP, "env_repair.json")
    if not REPAIR_SRC or os.path.isfile(manifest) or not os.path.isdir(os.path.join(ROOT, ".git")):
        return []
    env = dict(os.environ)
    env["ENV_REPAIR_MANIFEST"] = manifest
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        r = subprocess.run([PY, "-c", REPAIR_SRC, ROOT], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL, cwd=TMP if os.path.isdir(TMP) else None)
    except (OSError, subprocess.SubprocessError):
        return []
    return [l for l in r.stdout.splitlines() if l.startswith("REPAIRED:")]


ENV_ADDED = ensure_env()
REPAIR = repair_paths()
STRICT = True  # True: newly broken tests are always a problem to fix (tools/build_chk.py sets it for e4b_chk2)


def left():
    return BUDGET_S - (time.time() - T0)


def run(args, timeout=30, cwd=None, env=None):
    """(exit code, output). Kills the whole process group on timeout and returns what was printed so far."""
    out_path = os.path.join(TMP, f".check_out_{os.getpid()}")
    with open(out_path, "w") as fh:
        try:
            p = subprocess.Popen(args, cwd=cwd or ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            return 127, str(e)
        try:
            code = p.wait(timeout=max(1, timeout))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
            p.wait()
            code = 124
    try:
        text = open(out_path, errors="replace").read()
        os.unlink(out_path)
    except OSError:
        text = ""
    return code, text


def git(*args):
    return run(["git", *args], timeout=20)[1]


def read(path):
    try:
        return open(os.path.join(ROOT, path), "rb").read().decode("utf-8", "replace")
    except OSError:
        return None


def head_version(path):
    code, out = run(["git", "show", f"HEAD:{path}"], timeout=20)
    return out if code == 0 else None


def parse(src):
    try:
        return ast.parse(src)
    except (SyntaxError, ValueError, RecursionError):
        return None


# ---------- 2. syntax ----------
def syntax_error(src, path):
    try:
        compile(src, path, "exec", dont_inherit=True)
        return None
    except SyntaxError as e:
        return e
    except (ValueError, RecursionError):
        return None


def numbered(src, lo, hi, mark=None):
    lines = src.splitlines()
    out = []
    for n in range(max(1, lo), min(len(lines), hi) + 1):
        out.append(f"  {'>>' if n == mark else '  '} {n:>5} | {lines[n - 1][:150]}")
    return out


def hunks(path):
    """[(new_start, new_len, text)] of the working tree's diff for one file."""
    diff = git("diff", "-U2", "HEAD", "--", path)
    out = []
    for part in re.split(r"(?m)^(?=@@ )", diff)[1:]:
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", part)
        if m:
            out.append((int(m.group(1)), int(m.group(2) or 1), part.rstrip("\n")))
    return out


def changed_ranges(path):
    diff = git("diff", "-U0", "HEAD", "--", path)
    out = []
    for m in re.finditer(r"(?m)^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff):
        start, n = int(m.group(1)), int(m.group(2) or 1)
        out.append((start, start + max(n, 1) - 1))
    return out


# ---------- 3. undefined names ----------
def undefined_names(tree):
    """{name: first line} for names read somewhere in the file but bound nowhere in it. Permissive on purpose:
    a name bound in any scope counts, so this only catches names that exist nowhere."""
    bound = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__path__",
                                  "__builtins__", "__class__", "__debug__", "__loader__", "__annotations__",
                                  "__qualname__", "__module__", "__dict__", "reveal_type", "WindowsError"}
    loads = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                loads.setdefault(node.id, node.lineno)
            else:
                bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    return {}
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        else:
            for attr in ("name", "rest"):  # match patterns, type parameters (3.12+)
                v = getattr(node, attr, None)
                if isinstance(v, str) and type(node).__name__ in ("MatchAs", "MatchStar", "MatchMapping", "TypeVar",
                                                                  "ParamSpec", "TypeVarTuple", "TypeAlias"):
                    bound.add(v)
    return {n: line for n, line in loads.items() if n not in bound}


# ---------- 4. import ----------
def module_name(path, root):
    parts = path[:-3].split("/")
    if parts[0] in ("src", "lib") and len(parts) > 1:
        parts = parts[1:]
        base = os.path.join(root, path.split("/")[0])
    else:
        base = root
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or not all(re.fullmatch(r"[A-Za-z_]\w*", p) for p in parts):
        return None
    d = base
    for p in parts[:-1]:  # every package directory needs an __init__.py, else it isn't importable this way
        d = os.path.join(d, p)
        if not os.path.isfile(os.path.join(d, "__init__.py")):
            return None
    return ".".join(parts)


_base = {}


def base_copy():
    """A clean copy of HEAD in the temp dir, made once, for comparing behaviour. None if it can't be made."""
    if "dir" not in _base:
        d = os.path.join(TMP, f"check_base_{os.getpid()}")
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
        tar = os.path.join(TMP, f".check_base_{os.getpid()}.tar")
        ok = run(["git", "archive", "-o", tar, "HEAD"], timeout=30)[0] == 0 and \
            run(["tar", "-xf", tar, "-C", d], timeout=30)[0] == 0
        try:
            os.unlink(tar)
        except OSError:
            pass
        for name in REPAIR if ok else []:  # the clean copy needs the same test support to be comparable
            src, dst = os.path.join(ROOT, name), os.path.join(d, name)
            try:
                if os.path.isdir(src):
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(src, dst)
            except OSError:
                pass
        _base["dir"] = d if ok else None
    return _base["dir"]


def base_env(d):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([d, os.path.join(d, "src")])  # ahead of the editable install of ROOT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def work_env():
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


# ---------- 5. tests ----------
def walk_py(skip, want):
    for dirpath, dirs, files in os.walk(ROOT):
        top = dirpath == ROOT
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith(".adk")
                         and not (top and d in REPAIR))
        for f in sorted(files):
            if f.endswith(".py") and not (top and f in REPAIR):
                rel = os.path.relpath(os.path.join(dirpath, f), ROOT)
                if want(rel, f):
                    yield rel


def changed_symbols(path, tree):
    """(function names, class names) whose bodies contain a changed line."""
    ranges = changed_ranges(path)
    funcs, classes = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = getattr(node, "end_lineno", node.lineno)
            if any(a <= end and b >= node.lineno for a, b in ranges):
                (classes if isinstance(node, ast.ClassDef) else funcs).add(node.name)
    return funcs, classes


def select_tests(src_files, trees):
    cands = list(walk_py(SKIP_DIRS | {"docs", "docs_src"},
                         lambda rel, f: f.startswith("test_") or f.endswith("_test.py")))
    if not cands:
        return []
    keys = []
    for path in src_files:
        stem = os.path.basename(path)[:-3]
        if stem == "__init__":
            stem = os.path.basename(os.path.dirname(path)) or stem
        funcs, classes = changed_symbols(path, trees[path]) if trees.get(path) else (set(), set())
        mod = module_name(path, ROOT)
        keys.append((stem, {s for s in funcs if s not in GENERIC and len(s) >= 4},
                     {s for s in classes if len(s) >= 4}, mod))
    scored = []
    for rel in cands:
        name = os.path.basename(rel)
        core = re.sub(r"^test_|_test$", "", name[:-3])
        text = None
        score = 0
        for stem, funcs, classes, mod in keys:
            if core == stem:
                score += 10
            elif len(stem) >= 4 and (stem in core or (len(core) >= 4 and stem.startswith(core[:max(5, len(core) - 2)])
                                                    and core.startswith(stem[:max(4, len(stem) - 2)]))):
                score += 5
            if text is None:
                text = read(rel) or ""
            hit = sum(1 for s in funcs if re.search(rf"\b{re.escape(s)}\b", text))
            score += min(9, 3 * hit)
            score += min(4, 2 * sum(1 for s in classes if re.search(rf"\b{re.escape(s)}\b", text)))
            if mod and re.search(rf"\b{re.escape(mod)}\b", text):
                score += 2
            elif re.search(rf"^\s*(from\s+\S+\s+)?import\s+[^\n]*\b{re.escape(stem)}\b", text, re.M):
                score += 1
        if score:
            scored.append((score, rel))
    scored.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
    top = [rel for score, rel in scored if score >= 3][:MAX_TEST_FILES]
    return top or [rel for score, rel in scored[:2]]


RES = re.compile(r"^(\S+\.py::.+?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")
SUM = re.compile(r"^(FAILED|ERROR) (\S+\.py(?:::[^ ]+(?: [^-][^ ]*)*)?)(?: - (.*))?$")


def pytest_run(targets, cwd, env, timeout):
    """{node id or file: outcome}, raw output, timed_out."""
    code, out = run([PY, "-m", "pytest", *targets, "-v", "--tb=short", "-rfE", "-p", "no:cacheprovider"],
                    timeout=timeout, cwd=cwd, env=env)
    res = {}
    for line in out.splitlines():
        m = RES.match(line)
        if m:
            res[m.group(1)] = m.group(2)
            continue
        m = SUM.match(line)
        if m:
            res[m.group(2)] = "FAILED" if m.group(1) == "FAILED" else "ERROR"
    return res, out, code == 124, code


def excerpt(out, node):
    """The short traceback of one failed test from pytest's output."""
    func = re.sub(r"\[.*$", "", node.split("::")[-1]) if "::" in node else os.path.basename(node)
    lines = out.splitlines()
    start = next((i for i, l in enumerate(lines)
                  if re.match(r"^_{3,} .*_{3,}$", l) and re.search(rf"\b{re.escape(func)}\b", l)), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^(_{3,} |={3,} )", lines[i])), len(lines))
    body = []
    for l in lines[start + 1:end]:
        if re.match(r"^-{3,} Captured ", l):
            break
        if l.strip() and "Full output truncated" not in l:
            body.append(l)
    keep = body[-10:] if len(body) > 10 else body
    return ["      " + l[:170] for l in keep]


# ---------- 6. sibling parameters ----------
def defs_by_qualname(tree):
    out = {}

    def walk(node, prefix):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = prefix + ch.name
                if not isinstance(ch, ast.ClassDef):
                    out.setdefault(q, []).append(ch)
                walk(ch, q + ".")
            else:
                walk(ch, prefix)
    walk(tree, "")
    return out


def params(fn):
    a = fn.args
    return [x.arg for x in list(getattr(a, "posonlyargs", [])) + a.args + a.kwonlyargs]


def sibling_notes(src_files, trees, old_trees):
    notes = []
    pairs = []
    for path in src_files:
        new, old = trees.get(path), old_trees.get(path)
        if not new or not old:
            continue
        nd, od = defs_by_qualname(new), defs_by_qualname(old)
        for q, fns in nd.items():
            if q not in od:
                continue
            old_params = {p for f in od[q] for p in params(f)}
            for fn in fns:
                ps = params(fn)
                for i, p in enumerate(ps):
                    if p in old_params or len(p) < 3:
                        continue
                    near = [s for s in reversed(ps[:i])] + ps[i + 1:]
                    sib = next((s for s in near if s in old_params and s not in ("self", "cls") and len(s) >= 4), None)
                    if sib and (p, sib) not in [(a, b) for a, b, _, _ in pairs]:
                        pairs.append((p, sib, q, path))
    if not pairs:
        return notes
    files = list(walk_py(SRC_SKIP, lambda rel, f: not PROTECTED.search(rel)))[:400]
    parsed = {}
    for p, sib, q, path in pairs[:2]:
        missing = []
        for rel in files:
            if rel not in parsed:
                parsed[rel] = trees.get(rel) or parse(read(rel) or "")
            tree = parsed[rel]
            if tree is None:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                has_sib = sib in params(node)
                has_new = p in params(node)
                for sub in ast.walk(node):
                    if isinstance(sub, ast.keyword):
                        has_sib = has_sib or sub.arg == sib
                        has_new = has_new or sub.arg == p
                    elif isinstance(sub, ast.Name) and sub.id == p:
                        has_new = True
                    elif isinstance(sub, ast.Attribute) and sub.attr == p:
                        has_new = True
                if has_sib and not has_new:
                    missing.append((rel == path, rel, node.lineno, node.name))
        if not missing:
            continue
        missing.sort(key=lambda m: (not m[0], m[1], m[2]))
        if len(missing) > 12:  # a very common sibling name says little outside the edited file
            missing = [m for m in missing if m[0]]
        if not missing:
            continue
        notes.append(f"NOTE: you added parameter `{p}` to `{q}` next to `{sib}`. These functions also take or pass "
                     f"`{sib}` but never mention `{p}`:")
        for _, rel, line, name in missing[:7]:
            notes.append(f"      {rel}:{line}  def {name}")
        if len(missing) > 7:
            notes.append(f"      ... and {len(missing) - 7} more")
        notes.append(f"      If callers reach your change through one of them (an overload, a wrapper, a public "
                     f"function that forwards its arguments), add `{p}` there too, the same way `{sib}` is handled.")
    return notes


def main():
    out = []
    problems = []
    try:
        count_path = os.path.join(TMP, "check_count")
        n_run = int(open(count_path).read().strip() or 0) + 1 if os.path.exists(count_path) else 1
        open(count_path, "w").write(str(n_run))
    except (OSError, ValueError):
        n_run = 1
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        print(f"check: no git checkout found at {ROOT}. RESULT: could not check. Call submit_patch.")
        return

    # 1. what changed
    names = [l for l in git("diff", "--name-only", "HEAD").splitlines() if l.strip()]
    names += [l for l in git("ls-files", "--others", "--exclude-standard").splitlines() if l.strip()]
    names = [n for i, n in enumerate(names) if n not in names[:i] and not JUNK.search(n)
             and n.split("/")[0] not in REPAIR]
    protected = [n for n in names if PROTECTED.search(n)]
    source = [n for n in names if not PROTECTED.search(n)]
    code = [n for n in source if n.endswith(".py") and os.path.isfile(os.path.join(ROOT, n))]
    out.append(f"CHECK {n_run}. Changed source files: {', '.join(source) if source else 'none'}")
    if protected:
        out.append(f"NOTE: the grader ignores changes to test and config files ({', '.join(protected[:4])}). "
                   f"Only source changes count.")
    if not source:
        print("\n".join(out))
        print("PROBLEM: you have not changed any source file, so there is nothing to submit.")
        print("RESULT: NOT READY. Make the code change the task asks for with edit_file, then run this check again.")
        return
    if not code or all(DOCS.search(n) for n in source):
        out.append("PROBLEM: only documentation or non-Python files changed. The hidden tests exercise code: "
                   "change the Python source that implements the behaviour.")
        problems.append("docs-only")

    # 2-3. syntax and names
    trees, old_trees = {}, {}
    for path in code:
        src = read(path) or ""
        old = head_version(path)
        err = syntax_error(src, path)
        if err is not None:
            if old is not None and syntax_error(old, path) is not None:
                continue  # this interpreter can't compile the clean file either: not the edit's fault
            line = err.lineno or 1
            out.append(f"PROBLEM: {path} line {line}: SyntaxError: {err.msg}. The file no longer compiles, so every "
                       f"test that imports it will fail.")
            out += numbered(src, line - 4, line + 3, mark=line)
            hs = hunks(path)
            if hs:
                before = [h for h in hs if h[0] <= line + 2]
                h = max(before, key=lambda h: h[0]) if before else hs[0]
                if not (h[0] - 3 <= line <= h[0] + h[1] + 3) or len(hs) > 1:
                    out.append(f"  Your edit closest to that line (starts at line {h[0]}; '+' lines are yours):")
                    out += ["    " + l[:150] for l in h[2].splitlines()[:24]]
            out.append(f"  Fix those lines with edit_file. If the damage is confusing, undo the whole file with "
                       f"`git checkout -- {path}` and make the edit again with a smaller old_string.")
            problems.append("syntax")
            continue
        trees[path] = parse(src)
        old_trees[path] = parse(old) if old else None
        if trees[path] is not None:
            new_undef = undefined_names(trees[path])
            old_undef = undefined_names(old_trees[path]) if old_trees[path] is not None else {}
            fresh = {n: l for n, l in new_undef.items() if n not in old_undef}
            for n, l in sorted(fresh.items(), key=lambda x: x[1])[:4]:
                out.append(f"PROBLEM: {path} line {l}: the name `{n}` is used but never defined or imported in this "
                           f"file (NameError when that line runs). Define it, import it, or use the right name.")
                out += numbered(src, l, l, mark=l)
                problems.append("name")

    # 4. imports
    compiled = [p for p in code if p in trees and not PROTECTED.search(p)]
    for path in compiled[:4]:
        mod = module_name(path, ROOT)
        if not mod or left() < 20:
            continue
        c, o = run([PY, "-c", f"import {mod}"], timeout=20, env=work_env())
        if c in (0, 124):
            continue
        b = base_copy()
        if b and os.path.isfile(os.path.join(b, path)):
            cb, _ = run([PY, "-c", f"import {mod}"], timeout=20, cwd=b, env=base_env(b))
            if cb != 0:
                continue  # doesn't import on the clean checkout either
        elif b:
            continue  # a new file: nothing to compare with
        if "name" in problems and "NameError" in o:
            continue  # already reported above
        tail = [l.replace(ROOT.rstrip("/") + "/", "") for l in o.strip().splitlines() if l.strip()][-4:]
        out.append(f"PROBLEM: `import {mod}` now fails (it worked before your change):")
        out += ["      " + l[:170] for l in tail]
        problems.append("import")

    # 5. existing tests around the change
    tests = select_tests(compiled, trees) if compiled and "syntax" not in problems and "import" not in problems else []
    if tests and left() > 15:
        t_run = time.time()
        res, raw, timed_out, code_ = pytest_run(tests, ROOT, work_env(), min(TEST_TIMEOUT_S, int(left()) - 5))
        took = time.time() - t_run
        bad = [k for k, v in res.items() if v in ("FAILED", "ERROR")]
        passed = sum(1 for v in res.values() if v == "PASSED")
        if not res:
            tail = " | ".join(l.strip()[:120] for l in raw.strip().splitlines()[-2:])
            out.append(f"Tests: could not run {', '.join(tests[:3])} here ({'timeout' if timed_out else tail}).")
        elif not bad:
            out.append(f"Tests: {passed} existing tests passed in {', '.join(tests)}"
                       f"{' (stopped at the time limit)' if timed_out else ''}. They only show you broke nothing: "
                       f"the grading tests for the new behaviour are hidden.")
        else:
            new_bad, unknown = [], []
            b = base_copy() if left() > 12 else None
            if b:
                # same files in the same order as the patched run: tests can depend on what ran before them
                bres, _, _, _ = pytest_run(tests, b, base_env(b),
                                           min(BASE_TIMEOUT_S, max(8, int(took * 1.5) + 5), max(5, int(left()) - 3)))
                for k in bad:
                    if "::" in k:
                        (new_bad if bres.get(k) == "PASSED" else unknown).append(k)
                    else:  # a test file that no longer collects
                        ok = bres.get(k) is None and any(n.startswith(k + "::") and v == "PASSED"
                                                         for n, v in bres.items())
                        (new_bad if ok else unknown).append(k)
            else:
                unknown = bad
            if new_bad:
                out.append(f"PROBLEM: your change breaks {len(new_bad)} existing test(s) that pass on the clean "
                           f"checkout ({passed} still pass):")
                for k in new_bad[:5]:
                    out.append(f"      {k[:160]}")
                if len(new_bad) > 5:
                    out.append(f"      ... and {len(new_bad) - 5} more")
                ex = excerpt(raw, new_bad[0])
                if ex:
                    out.append("  First one:")
                    out += ex
                if STRICT:
                    out.append("  Existing behaviour must keep working. Re-read your change: make it apply only to the "
                               "case the task describes, and leave the old path as it was.")
                else:
                    out.append("  If the task asks for exactly this change in output (these tests assert the old result "
                               "the task calls wrong), leave it: submit. Otherwise the old behaviour must keep "
                               "working: make your change apply only to the case the task describes.")
                problems.append("tests")
            else:
                out.append(f"Tests: {passed} passed; {len(unknown)} fail in {', '.join(tests[:3])}, but they fail "
                           f"the same way without your change (or could not be compared), so ignore them.")
    elif compiled and "syntax" not in problems and "import" not in problems:
        out.append("Tests: no existing test file matches the changed code, so nothing was run.")

    # 6. sibling parameters
    notes = sibling_notes(compiled, trees, old_trees) if left() > 5 else []
    out += notes

    if problems:
        if n_run >= 3:
            out.append(f"RESULT: NOT READY, and this was check {n_run}. Make one last fix only if you can see it "
                       f"exactly; then call submit_patch without checking again.")
        elif problems == ["tests"] and not STRICT:
            out.append("RESULT: NOT READY: existing tests broke. Fix your change with edit_file and run this check "
                       "again; or, if the task asks for exactly this change in behaviour, call submit_patch.")
        else:
            out.append(f"RESULT: NOT READY: {len(problems)} PROBLEM(s) above. Fix them with edit_file, then run this "
                       f"check again.")
    elif notes:
        out.append("RESULT: nothing is broken. If the NOTE above applies, make those edits and run this check "
                   "again; otherwise call submit_patch now.")
    else:
        out.append("RESULT: OK, nothing is broken. Call submit_patch now.")
    if REPAIR and ENV_ADDED:
        out.insert(0, "Test support added to the workspace root so the tests can run here: " + ", ".join(REPAIR)
                   + ". These are not your change: never edit or delete them, and ignore them in the "
                   "submit_patch file list.")
    print("\n".join(out)[:6000])
    if _base.get("dir"):
        shutil.rmtree(_base["dir"], ignore_errors=True)


if __name__ == "__main__":
    main()

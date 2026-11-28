"""Minimal stand-in for the `attrs` library (`import attr`), which this sandbox does not have installed.

Covers what test code typically needs: `define` / `s` / `attrs` / `mutable` / `frozen` / `dataclass` class
decorators, `field` / `ib` / `attrib`, `Factory`, `fields`, `has`, `asdict`, `astuple` and `evolve`. Classes get
`__init__`, `__repr__`, `__eq__` and `__attrs_attrs__`. Validators and converters are run, slots are not created.
"""
import typing as _typing

_repr = repr
__version__ = "0.0"
__all__ = ["Attribute", "Factory", "NOTHING", "asdict", "astuple", "attrib", "attributes", "attrs", "dataclass",
           "define", "evolve", "field", "fields", "fields_dict", "frozen", "has", "ib", "mutable", "s"]


class _Nothing:
    def __repr__(self):
        return "NOTHING"

    def __bool__(self):
        return False


NOTHING = _Nothing()


class Factory:
    def __init__(self, factory, takes_self=False):
        self.factory, self.takes_self = factory, takes_self


class FrozenInstanceError(AttributeError):
    pass


class _CountingAttr:
    counter = 0

    def __init__(self, default, repr, init, eq, kw_only, validator, converter, type, metadata, alias):
        _CountingAttr.counter += 1
        self.counter = _CountingAttr.counter
        self.default, self.repr, self.init, self.eq, self.kw_only = default, repr, init, eq, kw_only
        self.validator, self.converter, self.type, self.metadata, self.alias = validator, converter, type, metadata, alias


def attrib(default=NOTHING, validator=None, repr=True, cmp=None, hash=None, init=True, metadata=None, type=None,
           converter=None, factory=None, kw_only=False, eq=None, order=None, on_setattr=None, alias=None):
    if factory is not None:
        default = Factory(factory)
    ca = _CountingAttr(default, repr, init, True if eq is None else eq, kw_only, validator, converter, type,
                       metadata or {}, alias)
    return ca


def field(*, default=NOTHING, validator=None, repr=True, hash=None, init=True, metadata=None, type=None,
          converter=None, factory=None, kw_only=False, eq=None, order=None, on_setattr=None, alias=None):
    return attrib(default=default, validator=validator, repr=repr, init=init, metadata=metadata, type=type,
                  converter=converter, factory=factory, kw_only=kw_only, eq=eq, alias=alias)


ib = attrib


class Attribute:
    __slots__ = ("name", "default", "validator", "repr", "eq", "order", "hash", "init", "metadata", "type",
                 "converter", "kw_only", "inherited", "on_setattr", "alias")

    def __init__(self, name, ca, type=None, inherited=False):
        self.name, self.default, self.validator, self.repr = name, ca.default, ca.validator, ca.repr
        self.eq = self.order = ca.eq
        self.hash, self.init, self.metadata = None, ca.init, ca.metadata
        self.type = ca.type if ca.type is not None else type
        self.converter, self.kw_only, self.inherited, self.on_setattr = ca.converter, ca.kw_only, inherited, None
        self.alias = ca.alias or name.lstrip("_")

    def __repr__(self):
        return "Attribute(name=%r, default=%r, repr=%r, init=%r, type=%r)" % (
            self.name, self.default, self.repr, self.init, self.type)


def _is_classvar(ann):
    return ann is _typing.ClassVar or getattr(ann, "__origin__", None) is _typing.ClassVar or (
        isinstance(ann, str) and "ClassVar" in ann)


def _collect(cls, auto_attribs):
    own, d = [], cls.__dict__
    anns = d.get("__annotations__", {})
    counted = {k: v for k, v in d.items() if isinstance(v, _CountingAttr)}
    if auto_attribs is None:
        auto_attribs = bool(anns) and all(k in anns for k in counted)
    if auto_attribs:
        for name, ann in anns.items():
            if _is_classvar(ann):
                continue
            v = d.get(name, NOTHING)
            own.append(Attribute(name, v if isinstance(v, _CountingAttr) else attrib(default=v), type=ann))
    else:
        for name, ca in sorted(counted.items(), key=lambda kv: kv[1].counter):
            own.append(Attribute(name, ca, type=anns.get(name)))
    names = {a.name for a in own}
    inherited = []
    for base in reversed(cls.__mro__[1:]):
        for a in getattr(base, "__attrs_attrs__", ()):
            if a.name not in names and all(a.name != i.name for i in inherited):
                b = Attribute.__new__(Attribute)
                for s in Attribute.__slots__:
                    setattr(b, s, getattr(a, s))
                b.inherited = True
                inherited.append(b)
    return tuple(inherited + own), own


def _build(cls, auto_attribs=None, init=True, repr=True, eq=True, frozen=False, kw_only=False, order=None):
    attributes, own = _collect(cls, auto_attribs)
    for a in own:
        if a.name in cls.__dict__:
            delattr(cls, a.name)
    cls.__attrs_attrs__ = attributes
    setter = object.__setattr__

    def __init__(self, *args, **kwargs):
        pos = [a for a in attributes if a.init and not (a.kw_only or kw_only)]
        if len(args) > len(pos):
            raise TypeError("%s.__init__() takes %d positional arguments but %d were given"
                            % (cls.__name__, len(pos) + 1, len(args) + 1))
        given = dict(zip((a.alias for a in pos), args))
        for k in kwargs:
            if k in given:
                raise TypeError("%s.__init__() got multiple values for argument %r" % (cls.__name__, k))
        given.update(kwargs)
        for a in attributes:
            if a.init and a.alias in given:
                value = given.pop(a.alias)
            elif isinstance(a.default, Factory):
                value = a.default.factory(self) if a.default.takes_self else a.default.factory()
            elif a.default is not NOTHING:
                value = a.default
            elif a.init:
                raise TypeError("%s.__init__() missing required argument: %r" % (cls.__name__, a.alias))
            else:
                continue
            if a.converter is not None:
                value = a.converter(value)
            setter(self, a.name, value)
        if given:
            raise TypeError("%s.__init__() got an unexpected keyword argument %r" % (cls.__name__, sorted(given)[0]))
        for a in attributes:
            if a.validator is not None and hasattr(self, a.name):
                for v in (a.validator if isinstance(a.validator, (list, tuple)) else [a.validator]):
                    v(self, a, getattr(self, a.name))
        post = getattr(self, "__attrs_post_init__", None)
        if post is not None:
            post()

    def __repr__(self):
        parts = []
        for a in attributes:
            if a.repr:
                value = getattr(self, a.name, NOTHING)
                parts.append("%s=%s" % (a.name, a.repr(value) if callable(a.repr) else _repr(value)))
        return "%s(%s)" % (type(self).__qualname__.rsplit(">.", 1)[-1], ", ".join(parts))

    def __eq__(self, other):
        if other.__class__ is not self.__class__:
            return NotImplemented
        return all(getattr(self, a.name, NOTHING) == getattr(other, a.name, NOTHING) for a in attributes if a.eq)

    if init and "__init__" not in cls.__dict__:
        cls.__init__ = __init__
    if repr and "__repr__" not in cls.__dict__:
        cls.__repr__ = __repr__
    if eq and "__eq__" not in cls.__dict__:
        cls.__eq__ = __eq__
        cls.__hash__ = (lambda self: hash(tuple(getattr(self, a.name, None) for a in attributes))) if frozen else None
    if frozen:
        def __setattr__(self, name, value):
            raise FrozenInstanceError("can't set attribute")

        def __delattr__(self, name):
            raise FrozenInstanceError("can't delete attribute")
        cls.__setattr__, cls.__delattr__ = __setattr__, __delattr__
    cls.__match_args__ = tuple(a.name for a in attributes if a.init and not a.kw_only)
    return cls


def _decorator(default_auto):
    def deco(maybe_cls=None, *, auto_attribs=default_auto, init=True, repr=True, eq=True, frozen=False,
             kw_only=False, order=None, **ignored):
        def wrap(cls):
            return _build(cls, auto_attribs=auto_attribs, init=init, repr=repr, eq=eq, frozen=frozen,
                          kw_only=kw_only, order=order)
        return wrap if maybe_cls is None else wrap(maybe_cls)
    return deco


define = mutable = _decorator(None)
s = attrs = attributes = _decorator(False)
dataclass = _decorator(True)


def frozen(maybe_cls=None, **kw):
    kw["frozen"] = True
    return define(maybe_cls, **kw) if maybe_cls is not None else define(**kw)


def has(cls):
    return getattr(cls, "__attrs_attrs__", None) is not None


def fields(cls):
    if not isinstance(cls, type):
        raise TypeError("Passed object must be a class.")
    attributes = getattr(cls, "__attrs_attrs__", None)
    if attributes is None:
        raise TypeError("%r is not an attrs-decorated class." % (cls,))
    return attributes


def fields_dict(cls):
    return {a.name: a for a in fields(cls)}


def asdict(inst, recurse=True, **ignored):
    out = {}
    for a in fields(type(inst)):
        v = getattr(inst, a.name)
        if recurse and has(type(v)):
            v = asdict(v)
        elif recurse and isinstance(v, (list, tuple, set)):
            v = type(v)(asdict(i) if has(type(i)) else i for i in v)
        elif recurse and isinstance(v, dict):
            v = {k: asdict(i) if has(type(i)) else i for k, i in v.items()}
        out[a.name] = v
    return out


def astuple(inst, recurse=True, **ignored):
    return tuple(astuple(v) if recurse and has(type(v)) else v
                 for v in (getattr(inst, a.name) for a in fields(type(inst))))


def evolve(inst, **changes):
    for a in fields(type(inst)):
        if a.init and a.alias not in changes:
            changes[a.alias] = getattr(inst, a.name)
    return type(inst)(**changes)


class _Validators:
    @staticmethod
    def instance_of(type_):
        def check(inst, attribute, value):
            if not isinstance(value, type_):
                raise TypeError("'%s' must be %r (got %r that is a %r)." % (attribute.name, type_, value, type(value)))
        return check

    @staticmethod
    def optional(validator):
        return lambda inst, attribute, value: None if value is None else validator(inst, attribute, value)

    @staticmethod
    def in_(options):
        def check(inst, attribute, value):
            if value not in options:
                raise ValueError("'%s' must be in %r (got %r)" % (attribute.name, options, value))
        return check


validators = _Validators()

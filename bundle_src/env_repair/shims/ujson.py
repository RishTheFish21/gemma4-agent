"""Minimal stand-in for `ujson`, which is not installed in this environment: the same calls on the standard
library's json module, with ujson's compact separators."""
import json

__version__ = "5.10.0"
__all__ = ["dumps", "dump", "loads", "load", "encode", "decode", "JSONDecodeError"]

JSONDecodeError = json.JSONDecodeError


def dumps(obj, ensure_ascii=True, indent=0, sort_keys=False, default=None, separators=None, **_ignored):
    if separators is None:
        separators = (",", ":") if not indent else (",", ": ")
    return json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent or None, sort_keys=sort_keys, default=default,
                      separators=separators)


def dump(obj, fp, **kwargs):
    fp.write(dumps(obj, **kwargs))


def loads(s, **_ignored):
    return json.loads(s)


def load(fp, **_ignored):
    return json.loads(fp.read())


encode = dumps
decode = loads

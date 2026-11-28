"""Minimal stand-in for `orjson`, which is not installed in this environment: `dumps` returns compact UTF-8
bytes and serializes the same extra types (dataclasses, datetimes, UUIDs, enums), using the standard library."""
import dataclasses
import datetime
import enum
import json
import uuid

__version__ = "3.10.0"
__all__ = ["dumps", "loads", "JSONDecodeError", "JSONEncodeError", "Fragment"]

OPT_APPEND_NEWLINE = 1 << 10
OPT_INDENT_2 = 1 << 0
OPT_NAIVE_UTC = 1 << 1
OPT_NON_STR_KEYS = 1 << 2
OPT_OMIT_MICROSECONDS = 1 << 3
OPT_PASSTHROUGH_DATACLASS = 1 << 11
OPT_PASSTHROUGH_DATETIME = 1 << 9
OPT_PASSTHROUGH_SUBCLASS = 1 << 8
OPT_SERIALIZE_DATACLASS = 1 << 4
OPT_SERIALIZE_NUMPY = 1 << 5
OPT_SERIALIZE_UUID = 1 << 6
OPT_SORT_KEYS = 1 << 7
OPT_STRICT_INTEGER = 1 << 12
OPT_UTC_Z = 1 << 13

JSONDecodeError = json.JSONDecodeError


class JSONEncodeError(TypeError):
    pass


class Fragment:
    def __init__(self, contents):
        self.contents = contents


def _key(k):
    if isinstance(k, str):
        return k
    if isinstance(k, enum.Enum):
        return _key(k.value)
    if isinstance(k, bool):
        return "true" if k else "false"
    if k is None:
        return "null"
    if isinstance(k, (datetime.datetime, datetime.date, datetime.time)):
        return k.isoformat()
    return str(k)


def dumps(obj, default=None, option=None):
    option = option or 0

    def convert(o):
        if isinstance(o, enum.Enum):
            return convert(o.value)
        if isinstance(o, dict):
            if not option & OPT_NON_STR_KEYS and any(not isinstance(k, str) for k in o):
                raise JSONEncodeError("Dict key must be str")
            return {_key(k): convert(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [convert(v) for v in o]
        if isinstance(o, float):
            return o if o == o and o not in (float("inf"), float("-inf")) else None  # orjson writes NaN as null
        if o is None or isinstance(o, (str, int, bool)):
            return o
        if dataclasses.is_dataclass(o) and not isinstance(o, type):
            return {f.name: convert(getattr(o, f.name)) for f in dataclasses.fields(o)}
        if isinstance(o, datetime.datetime):
            if option & OPT_OMIT_MICROSECONDS:
                o = o.replace(microsecond=0)
            if o.tzinfo is None and option & OPT_NAIVE_UTC:
                o = o.replace(tzinfo=datetime.timezone.utc)
            text = o.isoformat()
            return text[:-6] + "Z" if option & OPT_UTC_Z and text.endswith("+00:00") else text
        if isinstance(o, (datetime.date, datetime.time)):
            return o.isoformat()
        if isinstance(o, uuid.UUID):
            return str(o)
        if isinstance(o, Fragment):
            c = o.contents
            return json.loads(c.decode() if isinstance(c, (bytes, bytearray)) else c)
        if hasattr(o, "tolist") and option & OPT_SERIALIZE_NUMPY:
            return convert(o.tolist())
        if default is not None:
            return convert(default(o))
        raise JSONEncodeError("Type is not JSON serializable: %s" % type(o).__name__)

    try:
        text = json.dumps(convert(obj), ensure_ascii=False, allow_nan=False, sort_keys=bool(option & OPT_SORT_KEYS),
                          indent=2 if option & OPT_INDENT_2 else None,
                          separators=(",", ": ") if option & OPT_INDENT_2 else (",", ":"))
    except ValueError as e:  # NaN and infinities
        raise JSONEncodeError(str(e)) from None
    if option & OPT_APPEND_NEWLINE:
        text += "\n"
    return text.encode("utf-8")


def loads(data):
    if isinstance(data, (bytes, bytearray, memoryview)):
        data = bytes(data).decode("utf-8")
    return json.loads(data)

"""Minimal stand-in for `python-multipart`, which is not installed in this environment.

It provides the streaming, callback-driven parsers that Starlette and FastAPI use to read form bodies:
`QuerystringParser` (application/x-www-form-urlencoded), `MultipartParser` (multipart/form-data) and
`parse_options_header`. Input is fed with `write()` in chunks of any size; callbacks fire as soon as the
data they describe is complete.
"""
__version__ = "0.0.20"
__all__ = ["BaseParser", "MultipartParser", "QuerystringParser", "parse_options_header", "FormParserError",
           "MultipartParseError", "QuerystringParseError"]


class FormParserError(ValueError):
    """Base error class for the form parsers."""


class ParseError(FormParserError):
    offset = -1


class MultipartParseError(ParseError):
    """The multipart body is malformed."""


class QuerystringParseError(ParseError):
    """The urlencoded body is malformed."""


def _split_params(value):
    """Splits on semicolons that are outside double quotes."""
    parts, cur, quoted, i = [], [], False, 0
    while i < len(value):
        ch = value[i]
        if quoted and ch == "\\" and i + 1 < len(value):
            cur.append(value[i:i + 2])
            i += 2
            continue
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def parse_options_header(value):
    """Splits a header such as `form-data; name="a"; filename="b.txt"` into (b"form-data", {b"name": b"a", ...})."""
    if not value:
        return b"", {}
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    if ";" not in value:
        return value.lower().strip().encode("latin-1"), {}
    main, *params = _split_params(value)
    options = {}
    for param in params:
        key, sep, val = param.partition("=")
        key, val = key.strip().lower(), val.strip()
        if not sep:
            key, val = param.strip(), ""
        if "*" in key:  # RFC 2231 extended parameters are not allowed in form data; the plain one counts
            continue
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            val = val[1:-1].replace("\\\\", "\\").replace('\\"', '"')
        if key == "filename" and (val[1:3] == ":\\" or val[:2] == "\\\\"):
            val = val.split("\\")[-1]  # some clients send a full Windows path
        options[key.encode("latin-1")] = val.encode("latin-1")
    return main.strip().lower().encode("latin-1"), options


class BaseParser:
    def __init__(self):
        self.callbacks = {}

    def callback(self, name, data=None, start=None, end=None):
        func = self.callbacks.get("on_" + name)
        if func is None:
            return
        if data is not None:
            if start is not None and start == end:
                return
            func(data, start, end)
        else:
            func()

    def set_callback(self, name, new_func):
        if new_func is None:
            self.callbacks.pop("on_" + name, None)
        else:
            self.callbacks["on_" + name] = new_func

    def close(self):
        pass

    def finalize(self):
        pass


class QuerystringParser(BaseParser):
    """Parses `a=1&b=2`. Callbacks: on_field_start, on_field_name, on_field_data, on_field_end, on_end."""

    def __init__(self, callbacks=None, strict_parsing=False, max_size=float("inf")):
        super().__init__()
        self.callbacks = dict(callbacks or {})
        self.strict_parsing = strict_parsing
        self.max_size = max_size
        self._seen = 0
        self._buf = b""
        self._done = False

    def _field(self, raw):
        if not raw:
            if self.strict_parsing:
                raise QuerystringParseError("Skipping duplicate ampersand/semicolon")
            return
        name, sep, value = raw.partition(b"=")
        if not sep and self.strict_parsing:
            raise QuerystringParseError("Field %r has no '='" % raw)
        self.callback("field_start")
        self.callback("field_name", name, 0, len(name))
        self.callback("field_data", value, 0, len(value))
        self.callback("field_end")

    def write(self, data):
        length = len(data)
        if self._seen + length > self.max_size:
            data = data[: max(0, int(self.max_size - self._seen))]
        self._seen += len(data)
        self._buf += data
        fields = self._buf.split(b"&")
        self._buf = fields.pop()
        for raw in fields:
            self._field(raw)
        return length

    def finalize(self):
        if self._done:
            return
        self._done = True
        if self._buf:
            raw, self._buf = self._buf, b""
            self._field(raw)
        self.callback("end")


_TOKEN = frozenset(b"!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


class MultipartParser(BaseParser):
    """Parses a multipart body. Callbacks: on_part_begin, on_header_field, on_header_value, on_header_end,
    on_headers_finished, on_part_data, on_part_end, on_end."""

    def __init__(self, boundary, callbacks=None, max_size=float("inf")):
        super().__init__()
        if isinstance(boundary, str):
            boundary = boundary.encode("latin-1")
        self.callbacks = dict(callbacks or {})
        self.max_size = max_size
        self._seen = 0
        self._delim = b"--" + boundary
        self._buf = b""
        self._state = "start"  # start -> after_delim -> headers -> data -> ... -> end
        self._ended = False

    def write(self, data):
        length = len(data)
        if self._seen + length > self.max_size:
            data = data[: max(0, int(self.max_size - self._seen))]
        self._seen += len(data)
        self._buf += data
        while self._step():
            pass
        return length

    def _step(self):
        """Consumes one syntactic unit from the buffer. False when more input is needed."""
        buf, delim = self._buf, self._delim
        if self._state == "start":
            stripped = buf.lstrip(b"\r\n")
            if len(stripped) < len(delim):
                if not delim.startswith(stripped):
                    raise MultipartParseError("Did not find boundary at the start of the body")
                return False
            if not stripped.startswith(delim):
                raise MultipartParseError("Did not find boundary at the start of the body")
            self._buf = stripped[len(delim):]
            self._state = "after_delim"
            return True
        if self._state == "after_delim":
            if len(buf) < 2:
                return False
            if buf[:2] == b"--":
                self._buf = b""
                self._state = "end"
                self._finish()
                return False
            line_end = buf.find(b"\n")
            if line_end < 0:
                if buf.strip(b" \t\r"):
                    raise MultipartParseError("Expected a line break after the boundary")
                return False
            if buf[:line_end].strip(b" \t\r"):
                raise MultipartParseError("Expected a line break after the boundary")
            self._buf = buf[line_end + 1:]
            self._state = "headers"
            self.callback("part_begin")
            return True
        if self._state == "headers":
            line_end = buf.find(b"\n")
            if line_end < 0:
                return False
            line = buf[:line_end].rstrip(b"\r")
            self._buf = buf[line_end + 1:]
            if not line:
                self._state = "data"
                self.callback("headers_finished")
                return True
            name, sep, value = line.partition(b":")
            if not sep or not name or any(c not in _TOKEN for c in name):
                raise MultipartParseError("Malformed part header %r" % line)
            value = value.lstrip(b" \t")
            self.callback("header_field", name, 0, len(name))
            self.callback("header_value", value, 0, len(value))
            self.callback("header_end")
            return True
        if self._state == "data":
            closing = b"\r\n" + delim
            at = buf.find(closing)
            if at >= 0:
                self.callback("part_data", buf, 0, at)
                self.callback("part_end")
                self._buf = buf[at + len(closing):]
                self._state = "after_delim"
                return True
            safe = len(buf) - (len(closing) - 1)  # the tail could be the start of the closing boundary
            if safe > 0:
                self.callback("part_data", buf, 0, safe)
                self._buf = buf[safe:]
            return False
        return False  # "end": anything after the last boundary is ignored

    def _finish(self):
        if not self._ended:
            self._ended = True
            self.callback("end")

    def finalize(self):
        self._finish()

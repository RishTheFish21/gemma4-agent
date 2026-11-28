"""Test support: this checkout's lock file pins pygments @@LOCK@@ and its tests compare highlighted output
character for character, but the sandbox has a newer pygments that colours a few things differently. This
package loads the installed pygments unchanged, then puts back the @@LOCK@@ behaviour in the places where
later releases changed what the Python lexers emit or what the monokai style looks like."""
import os as _os
import sys as _sys

_LOCK = @@LOCKT@@
_here = _os.path.dirname(_os.path.dirname(_os.path.realpath(__file__)))
_real = None
for _p in _sys.path:
    _d = _os.path.realpath(_p or _os.getcwd())
    if _d != _here and _os.path.isfile(_os.path.join(_d, "pygments", "__init__.py")):
        _real = _os.path.join(_d, "pygments")
        break
if _real is None:
    raise ImportError("pygments is not installed")
__path__ = [_real]
__file__ = _os.path.join(_real, "__init__.py")
if __spec__ is not None:
    __spec__.submodule_search_locations = __path__
with open(__file__, "rb") as _f:
    exec(compile(_f.read(), __file__, "exec"))


def _version(text):
    out = []
    for part in text.split(".")[:3]:
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out + [0] * (3 - len(out)))


def _between(release):
    """Did `release` change behaviour between the pinned version and the installed one?"""
    return _LOCK < release <= _version(__version__)


def _restyle(module, name, changes):
    import importlib
    mod = importlib.import_module(module)
    old = getattr(mod, name)
    styles = dict(old.styles)
    styles.update(changes)
    body = {k: v for k, v in vars(old).items() if k not in ("__dict__", "__weakref__", "styles", "_styles")}
    body["styles"] = styles
    setattr(mod, name, type(old)(name, old.__bases__, body))


def _relex(classes, groups, states=None):
    """Gives the listed rules the token types they had before; `groups` maps a rule's regex to those types."""
    from pygments.lexer import bygroups
    for cls in classes:
        for state, rules in cls.tokens.items():
            if states is not None and state not in states:
                continue
            for i, rule in enumerate(rules):
                if type(rule) is tuple and len(rule) >= 2 and type(rule[0]) is str and rule[0] in groups:
                    rules[i] = (rule[0], bygroups(*groups[rule[0]])) + tuple(rule[2:])
        if "_tokens" in vars(cls):
            del cls._tokens


def _pin():
    from pygments.token import Comment, Error, Generic, Keyword, Name, Operator, Text
    if _between((2, 21, 0)):  # 2.21 gave monokai colours for builtins, errors and tracebacks
        _restyle("pygments.styles.monokai", "MonokaiStyle",
                 {Name.Builtin: "", Generic.Error: "", Generic.Traceback: ""})
    if _between((2, 19, 0)):  # 2.19 retyped the blanks after def/class/from/import as Whitespace
        from pygments.lexers.python import Python2Lexer, PythonLexer
        _relex([PythonLexer, Python2Lexer], {
            r"(def)((?:\s|\\\s)+)": (Keyword, Text),
            r"(class)((?:\s|\\\s)+)": (Keyword, Text),
            r"(from)((?:\s|\\\s)+)": (Keyword.Namespace, Text),
            r"(import)((?:\s|\\\s)+)": (Keyword.Namespace, Text),
        }, states=("root",))
        _relex([PythonLexer], {
            r"(\s+)(as)(\s+)": (Text, Keyword, Text),
            r"(\s*)(,)(\s*)": (Text, Operator, Text),
            r"(\s+)(import)\b": (Text, Keyword.Namespace),
        }, states=("import", "fromimport"))
    if _between((2, 16, 0)):  # 2.16 raised the contrast of monokai's reds and greys
        _restyle("pygments.styles.monokai", "MonokaiStyle", {
            Error: "#960050 bg:#1e0010", Comment: "#75715e", Keyword.Namespace: "#f92672", Operator: "#f92672",
            Name.Tag: "#f92672", Generic.Deleted: "#f92672", Generic.Prompt: "bold #f92672",
            Generic.Subheading: "#75715e"})


try:
    _pin()
except Exception:  # an installed pygments this file does not know: leave it exactly as it is
    pass

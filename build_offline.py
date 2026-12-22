"""
The calculators for use without internet (owner, 22 Dec 2026): webapp/calc-engine.js is GENERATED from calculators.py,
clinical_calc.py and renal_calc.py, so there is still one set of formulas. Never edit it by hand: change the Python, then
run `python3 build_offline.py`. test_offline_calc.py checks that the committed files are what this makes and compares both
versions on thousands of inputs.

It also makes webapp/offline.html (the page the service worker shows with no connection: the calculators' own screen from
index.html, with calc.js) and puts a hash of the offline files in sw.js, so phones fetch them again when they change.

The converter knows only the Python these three files use, and stops with an error on anything else.
"""
import ast
import hashlib
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "webapp")
MODULES = [("clinical_calc.py", "clinical_calc"), ("renal_calc.py", "renal_calc"), ("calculators.py", "calculators")]

RUNTIME = r"""
// Python's behaviour where JavaScript's differs.
class PyError extends Error {}
class ValueError extends PyError {}
class TypeError_ extends PyError {}
class ZeroDivisionError extends PyError {}
class OverflowError extends PyError {}
class IndexError extends PyError {}
class KeyError extends PyError {}
const T = (x) => !(x == null || x === false || x === 0 || x === "" || (Array.isArray(x) && !x.length));
const or = (a, b) => (T(a) ? a : b());
const get = (o, k, d = null) => (Object.prototype.hasOwnProperty.call(o, k) ? o[k] : d);
const at = (o, k) => {
  if (Array.isArray(o)) {
    const i = k < 0 ? o.length + k : k;
    if (!Number.isInteger(i) || i < 0 || i >= o.length) throw new IndexError("index");
    return o[i];
  }
  if (!Object.prototype.hasOwnProperty.call(o, k)) throw new KeyError(String(k));
  return o[k];
};
class Day { constructor(n) { this.n = n; } }                       // a date: days since 1970-01-01
class Delta { constructor(days) { this.days = Math.floor(days); } }
const add = (a, b) => (a instanceof Day ? new Day(a.n + b.days) : Array.isArray(a) ? a.concat(b) : a + b);
const sub = (a, b) => (a instanceof Day ? new Delta(a.n - b.n) : a - b);
const finite = (x) => { if (!Number.isFinite(x)) throw new OverflowError("range"); return x; };
const div = (a, b) => { if (b === 0) throw new ZeroDivisionError("division by zero"); return a / b; };
const pow = (a, b) => { if (a === 0 && b < 0) throw new ZeroDivisionError("0.0 to a negative power"); return finite(Math.pow(a, b)); };
const isin = (x, box) => (Array.isArray(box) ? box.includes(x) : typeof box === "string" ? box.includes(x) : Object.prototype.hasOwnProperty.call(box, x));
const divmod = (a, b) => { const q = Math.floor(div(a, b)); return [q, a - q * b]; };
const range = (a, b) => { const out = []; for (let i = a; i < b; i++) out.push(i); return out; };
const sum = (xs) => xs.reduce((a, b) => a + b, 0);
const float = (x) => {
  if (typeof x === "number") return x;
  if (typeof x === "boolean") return x ? 1 : 0;
  if (typeof x !== "string") throw new TypeError_("float");
  const s = x.trim();
  if (/^[+-]?inf(inity)?$/i.test(s)) return s[0] === "-" ? -Infinity : Infinity;
  if (/^[+-]?nan$/i.test(s)) return NaN;
  if (!/^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(s)) throw new ValueError("float");
  return Number(s);
};
const int = (x) => {
  if (typeof x === "string") { if (!/^\s*[+-]?\d+\s*$/.test(x)) throw new ValueError("int"); return parseInt(x, 10); }
  if (x == null) throw new TypeError_("int");
  if (!Number.isFinite(Number(x))) throw new ValueError("int");
  return Math.trunc(Number(x));
};
// f"{x:.2f}": like toFixed, but an exact half goes to the even digit, as in Python.
const fixed = (x, d) => {
  let s = Math.abs(x).toFixed(d);
  const exact = Math.abs(x).toFixed(Math.min(100, d + 60));
  const dot = exact.indexOf(".");
  const cut = dot + 1 + d;
  if (/^50*$/.test(exact.slice(cut))) {
    const down = exact.slice(0, d ? cut : dot);
    const last = Number(down.replace(".", "").slice(-1));
    if (last % 2 === 0) s = down;
  }
  return (x < 0 || Object.is(x, -0) ? "-" : "") + s;
};
const round = (x, d = null) => (d === null ? Number(fixed(x, 0)) : Number(fixed(x, d)));
const thousands = (s) => s.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
const general = (x) => {                                            // f"{x:g}"
  if (x === 0) return "0";
  const [m, e] = x.toExponential(5).split("e");
  const trim = (t) => (t.includes(".") ? t.replace(/0+$/, "").replace(/\.$/, "") : t);
  const n = Number(e);
  if (n < -4 || n >= 6) return `${trim(m)}e${n < 0 ? "-" : "+"}${String(Math.abs(n)).padStart(2, "0")}`;
  return trim(x.toFixed(Math.max(0, 5 - n)));
};
const math = {
  inf: Infinity, pi: Math.PI,
  sqrt: (x) => { if (x < 0) throw new ValueError("math domain error"); return Math.sqrt(x); },
  log: (x) => { if (!(x > 0)) throw new ValueError("math domain error"); return Math.log(x); },
  exp: (x) => finite(Math.exp(x)), floor: Math.floor, ceil: Math.ceil, isfinite: Number.isFinite,
};
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const today = () => { const d = new Date(); return new Day(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 864e5); };
const isoday = (s) => {
  const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(s);
  if (!m) throw new ValueError("date");
  const t = Date.UTC(+m[1], +m[2] - 1, +m[3]), d = new Date(t);
  if (d.getUTCMonth() !== +m[2] - 1 || d.getUTCDate() !== +m[3]) throw new ValueError("date");
  return new Day(t / 864e5);
};
const dayText = (day) => { const d = new Date(day.n * 864e5); return `${String(d.getUTCDate()).padStart(2, "0")} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`; };
const lstrip = (s, cs) => { let i = 0; while (i < s.length && cs.includes(s[i])) i++; return s.slice(i); };
const rstrip = (s, cs) => { let i = s.length; while (i > 0 && cs.includes(s[i - 1])) i--; return s.slice(0, i); };
const capitalize = (s) => s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();
""".strip()

JS_WORDS = {"default", "function", "var", "let", "const", "new", "delete", "switch", "case", "this", "void", "typeof",
            "in", "do", "enum", "export", "super", "throw", "catch", "null", "true", "false"}
# a Python variable named like one of the helpers above gets a "_" too, or it would hide the helper
JS_WORDS |= set(re.findall(r"^(?:const|class) (\w+)", RUNTIME, re.M))
BUILTIN_ERRORS = {"ValueError": "ValueError", "TypeError": "TypeError_", "ZeroDivisionError": "ZeroDivisionError",
                  "OverflowError": "OverflowError", "IndexError": "IndexError", "KeyError": "KeyError"}


def q(text):
    import json
    return json.dumps(text, ensure_ascii=False)


class Converter:
    def __init__(self, tree, name, signatures):
        self.tree, self.name, self.sig = tree, name, signatures
        self.alias = {}
        self.tmp = 0

    def fail(self, node, why=""):
        raise SystemExit(f"{self.name}.py:{getattr(node, 'lineno', '?')}: can't convert {type(node).__name__} {why}")

    def name_of(self, n):
        return n + "_" if n in JS_WORDS else n

    # --- expressions ---
    def cond(self, n):
        """A condition: a real JS boolean stays, anything else goes through Python's truth."""
        if isinstance(n, ast.Compare) or (isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not)):
            return self.ex(n)
        if isinstance(n, ast.BoolOp):
            return "(" + (" && " if isinstance(n.op, ast.And) else " || ").join(self.cond(v) for v in n.values) + ")"
        return f"T({self.ex(n)})"

    def ex(self, n):
        m = getattr(self, "x_" + type(n).__name__, None)
        return m(n) if m else self.fail(n)

    def x_Constant(self, n):
        v = n.value
        if v is None:
            return "null"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return q(v)
        if isinstance(v, (int, float)):
            return repr(v)
        self.fail(n)

    def x_Name(self, n):
        return self.name_of(n.id)

    def x_Attribute(self, n):
        if n.attr == "days":
            return f"{self.ex(n.value)}.days"
        if isinstance(n.value, ast.Name) and (n.value.id in self.alias or n.value.id == "math"):
            return f"{self.alias.get(n.value.id, 'math')}.{n.attr}"
        self.fail(n, n.attr)

    def x_List(self, n):
        return "[" + ", ".join(("..." + self.ex(e.value)) if isinstance(e, ast.Starred) else self.ex(e) for e in n.elts) + "]"

    x_Tuple = x_List

    def x_Dict(self, n):
        return "{" + ", ".join(f"[{self.ex(k)}]: {self.ex(v)}" for k, v in zip(n.keys, n.values)) + "}"

    def x_Subscript(self, n):
        if isinstance(n.slice, ast.Slice):
            self.fail(n, "slice")
        return f"at({self.ex(n.value)}, {self.ex(n.slice)})"

    def x_IfExp(self, n):
        return f"({self.cond(n.test)} ? {self.ex(n.body)} : {self.ex(n.orelse)})"

    def x_BoolOp(self, n):
        if all(isinstance(v, (ast.Compare, ast.BoolOp)) or (isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not))
               for v in n.values):
            return self.cond(n)
        if isinstance(n.op, ast.Or):
            out = self.ex(n.values[-1])
            for v in reversed(n.values[:-1]):
                out = f"or({self.ex(v)}, () => {out})"
            return out
        self.fail(n, "and as a value")

    def x_UnaryOp(self, n):
        if isinstance(n.op, ast.Not):
            return f"!{self.cond(n.operand)}" if self.cond(n.operand)[0] in "T(" else f"!({self.cond(n.operand)})"
        if isinstance(n.op, ast.USub):
            return f"(-{self.ex(n.operand)})"
        self.fail(n)

    def x_BinOp(self, n):
        a, b = self.ex(n.left), self.ex(n.right)
        op = type(n.op).__name__
        if op in ("Add", "Sub", "Div", "Pow"):
            return f"{op.lower()}({a}, {b})"
        if op == "Mult":
            return f"({a} * {b})"
        self.fail(n, op)

    def x_Compare(self, n):
        parts, left = [], n.left
        for op, right in zip(n.ops, n.comparators):
            a, b, k = self.ex(left), self.ex(right), type(op).__name__
            if k in ("Is", "IsNot"):
                if not (isinstance(right, ast.Constant) and right.value in (None, True, False)):
                    self.fail(n, "is")
                eq = "==" if right.value is None else "==="
                parts.append(f"{a} {'!' + eq[1:] if k == 'IsNot' else eq} {b}")
            elif k in ("In", "NotIn"):
                parts.append(("!" if k == "NotIn" else "") + f"isin({a}, {b})")
            else:
                parts.append(f"{a} {dict(Lt='<', LtE='<=', Gt='>', GtE='>=', Eq='===', NotEq='!==')[k]} {b}")
            left = right
        return "(" + " && ".join(parts) + ")"

    def x_JoinedStr(self, n):
        out = []
        for v in n.values:
            if isinstance(v, ast.Constant):
                out.append(q(v.value))
                continue
            x = self.ex(v.value)
            if v.format_spec is None:
                out.append(f"String({x})")
                continue
            spec = v.format_spec.values
            text = "".join(s.value for s in spec if isinstance(s, ast.Constant))
            if text == "g":
                out.append(f"general({x})")
            elif text == ",.0f":
                out.append(f"thousands(fixed({x}, 0))")
            elif text == ".f" and len(spec) == 3:
                out.append(f"fixed({x}, {self.ex(spec[1].value)})")
            else:
                self.fail(n, f"format {text!r}")
        return "(" + " + ".join(['""'] + out) + ")"

    def comp(self, n):
        if len(n.generators) != 1:
            self.fail(n)
        g = n.generators[0]
        src, target = self.ex(g.iter), self.target(g.target)
        for c in g.ifs:
            src += f".filter(({target}) => {self.cond(c)})"
        return f"{src}.map(({target}) => ({self.ex(n.elt)}))"

    x_ListComp = x_GeneratorExp = comp

    def x_Lambda(self, n):
        return f"(({', '.join(self.name_of(a.arg) for a in n.args.args)}) => ({self.ex(n.body)}))"

    ISINSTANCE = {"str": "typeof {0} === 'string'", "bool": "typeof {0} === 'boolean'", "dict": "({0} !== null && typeof {0} === 'object')",
                  "int": "Number.isInteger({0})", "float": "typeof {0} === 'number'", "CalcError": "{0} instanceof CalcError"}

    def x_Call(self, n):
        f, args = n.func, n.args
        if isinstance(f, ast.Attribute):
            path = ast.unparse(f)
            if path == "datetime.date.today":
                return "today()"
            if path == "datetime.date.fromisoformat":
                return f"isoday({self.ex(args[0])})"
            if path == "datetime.timedelta" and [k.arg for k in n.keywords] == ["days"]:
                return f"new Delta({self.ex(n.keywords[0].value)})"
            if isinstance(f.value, ast.Name) and (f.value.id in self.alias or f.value.id == "math"):
                mod = self.alias.get(f.value.id, "math")
                return f"{mod}.{f.attr}({self.args(n, self.sig.get((mod, f.attr)))})"
            o, a = self.ex(f.value), [self.ex(x) for x in args]
            if f.attr == "update" and not args:
                return f"Object.assign({o}, {{{', '.join(f'{k.arg}: {self.ex(k.value)}' for k in n.keywords)}}})"
            if n.keywords:
                self.fail(n, "keywords")
            simple = {"get": "get({o}, {a})", "append": "{o}.push({a})", "insert": "{o}.splice({a0}, 0, {a1})",
                      "strip": "{o}.trim()", "upper": "{o}.toUpperCase()", "lower": "{o}.toLowerCase()",
                      "capitalize": "capitalize({o})", "rstrip": "rstrip({o}, {a})", "lstrip": "lstrip({o}, {a})",
                      "replace": "{o}.split({a0}).join({a1})", "join": "{a}.join({o})", "values": "Object.values({o})"}
            if f.attr == "strftime" and a == ['"%d %b %Y"']:
                return f"dayText({o})"
            if f.attr not in simple or (f.attr in ("strip", "upper", "lower") and a):
                self.fail(n, f.attr)
            return simple[f.attr].format(o=o, a=", ".join(a), a0=a[0] if a else "", a1=a[1] if len(a) > 1 else "")
        if isinstance(f, ast.Subscript):
            return f"{self.ex(f)}({self.args(n, None)})"
        if not isinstance(f, ast.Name):
            self.fail(n)
        a = [self.ex(x) for x in args]
        if f.id == "isinstance":
            kinds = args[1].elts if isinstance(args[1], ast.Tuple) else [args[1]]
            return "(" + " || ".join(self.ISINSTANCE[k.id].format(a[0]) for k in kinds) + ")"
        if f.id in ("max", "min"):
            return f"Math.{f.id}({', '.join(a)})"
        if f.id == "abs":
            return f"Math.abs({a[0]})"
        if f.id == "len":
            return f"{a[0]}.length"
        if f.id == "list":
            return f"[...{a[0]}]"
        if f.id == "str":
            return f"String({a[0]})"
        if f.id == "bool":
            return f"T({a[0]})"
        if f.id in ("float", "int", "round", "range", "divmod", "sum"):
            return f"{f.id}({', '.join(a)})"
        if f.id in self.classes or f.id in BUILTIN_ERRORS:
            return f"new {BUILTIN_ERRORS.get(f.id, f.id)}({', '.join(a)})"
        return f"{self.name_of(f.id)}({self.args(n, self.sig.get((self.name, f.id)))})"

    def args(self, n, params):
        out = [self.ex(x) for x in n.args]
        if n.keywords:
            if not params:
                self.fail(n, "keywords")
            given = {k.arg: self.ex(k.value) for k in n.keywords}
            last = max(params.index(k) for k in given)
            out += [given.get(p, "undefined") for p in params[len(out):last + 1]]
        return ", ".join(out)

    # --- statements ---
    def target(self, t):
        if isinstance(t, ast.Name):
            return self.name_of(t.id)
        if isinstance(t, ast.Tuple):
            return "[" + ", ".join(self.target(e) for e in t.elts) + "]"
        self.fail(t)

    def names(self, t):
        return [self.name_of(t.id)] if isinstance(t, ast.Name) else \
            [x for e in t.elts for x in self.names(e)] if isinstance(t, ast.Tuple) else []

    def block(self, body, ind):
        return "".join(self.st(s, ind) for s in body)

    def st(self, s, ind):
        p = "  " * ind
        k = type(s).__name__
        if k == "Expr":
            return "" if isinstance(s.value, ast.Constant) else f"{p}{self.ex(s.value)};\n"
        if k == "Assert" or k == "Pass":
            return ""
        if k == "Return":
            return f"{p}return {self.ex(s.value) if s.value else 'null'};\n"
        if k == "Raise":
            return f"{p}throw {self.ex(s.exc) if s.exc else self.caught};\n"
        if k == "Assign":
            if len(s.targets) != 1:
                self.fail(s)
            t = s.targets[0]
            if isinstance(t, ast.Subscript):
                return f"{p}{self.ex(t.value)}[{self.ex(t.slice)}] = {self.ex(s.value)};\n"
            return f"{p};{self.target(t)} = {self.ex(s.value)};\n" if isinstance(t, ast.Tuple) else f"{p}{self.target(t)} = {self.ex(s.value)};\n"
        if k == "AnnAssign":
            return f"{p}{self.target(s.target)} = {self.ex(s.value)};\n"
        if k == "AugAssign":
            op = {"Add": "+", "Sub": "-", "Mult": "*"}.get(type(s.op).__name__) or self.fail(s)
            t = self.target(s.target)
            v = self.ex(s.value)
            return f"{p}{t} = {'add' if op == '+' else 'sub'}({t}, {v});\n" if op != "*" else f"{p}{t} = {t} * ({v});\n"
        if k == "If":
            out = f"{p}if ({self.cond(s.test)}) {{\n{self.block(s.body, ind + 1)}{p}}}"
            return out + (f" else {{\n{self.block(s.orelse, ind + 1)}{p}}}\n" if s.orelse else "\n")
        if k == "For" and not s.orelse:
            return f"{p}for (const {self.target(s.target)} of {self.ex(s.iter)}) {{\n{self.block(s.body, ind + 1)}{p}}}\n"
        if k == "Try" and not s.orelse and not s.finalbody:
            self.tmp += 1
            e, before = f"err{self.tmp}", getattr(self, "caught", None)
            out, self.caught = f"{p}try {{\n{self.block(s.body, ind + 1)}{p}}} catch ({e}) {{\n", e
            for h in s.handlers:
                kinds = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
                test = " || ".join(f"{e} instanceof {BUILTIN_ERRORS.get(getattr(x, 'id', ''), self.ex(x))}" for x in kinds)
                bind = f"{p}    const {h.name} = {e};\n" if h.name else ""
                out += f"{p}  if ({test}) {{\n{bind}{self.block(h.body, ind + 2)}{p}  }}\n"
            # a KeyError inside a formula (never expected) and JS's own errors are passed on
            out += f"{p}  throw {e};\n{p}}}\n"
            self.caught = before
            return out
        if k == "FunctionDef":
            return self.fn(s, ind)
        if k == "ClassDef":
            base = BUILTIN_ERRORS.get(s.bases[0].id, s.bases[0].id)
            return f"{p}class {s.name} extends {base} {{}}\n"
        self.fail(s)

    def assigned(self, body):
        out = []
        for s in body:
            if isinstance(s, ast.Assign):
                out += [x for t in s.targets for x in self.names(t)]
            elif isinstance(s, (ast.AnnAssign, ast.AugAssign)):
                out += self.names(s.target)
            for part in ("body", "orelse"):
                if isinstance(s, (ast.If, ast.For, ast.Try)):
                    out += self.assigned(getattr(s, part))
            if isinstance(s, ast.Try):
                out += [x for h in s.handlers for x in self.assigned(h.body)]
        return out

    def fn(self, s, ind):
        p, a = "  " * ind, s.args
        if a.vararg or a.kwarg or a.kwonlyargs:
            self.fail(s, "arguments")
        first = len(a.args) - len(a.defaults)
        params = [self.name_of(x.arg) + (f" = {self.ex(a.defaults[i - first])}" if i >= first else "")
                  for i, x in enumerate(a.args)]
        local = sorted(set(self.assigned(s.body)) - {self.name_of(x.arg) for x in a.args})
        return (f"{p}function {s.name}({', '.join(params)}) {{\n"
                + (f"{p}  let {', '.join(local)};\n" if local else "") + self.block(s.body, ind + 1) + f"{p}}}\n")

    def module(self):
        self.classes = {s.name for s in self.tree.body if isinstance(s, ast.ClassDef)}
        body = []
        for s in self.tree.body:
            if isinstance(s, ast.Import):
                for x in s.names:
                    if x.name not in ("math", "datetime"):
                        self.alias[x.asname or x.name] = x.name
            elif isinstance(s, ast.ImportFrom):
                self.fail(s)
            else:
                body.append(s)
        top = sorted(set(self.assigned(body)))
        names = [s.name for s in body if isinstance(s, (ast.FunctionDef, ast.ClassDef))] + top
        return (f"const {self.name} = (() => {{\n" + (f"  let {', '.join(top)};\n" if top else "") + self.block(body, 1)
                + f"  return {{ {', '.join(names)} }};\n}})();\n")


def engine():
    trees = {name: ast.parse(open(os.path.join(HERE, path), encoding="utf-8").read()) for path, name in MODULES}
    signatures = {(name, s.name): [a.arg for a in s.args.args] for name, t in trees.items() for s in t.body
                  if isinstance(s, ast.FunctionDef)}
    parts = [Converter(trees[name], name, signatures).module() for _, name in MODULES]
    return ("// GENERATED by build_offline.py from calculators.py, clinical_calc.py and renal_calc.py. Do not edit:\n"
            "// change the Python and run `python3 build_offline.py`.\n"
            "const MedCalc = (() => {\n\"use strict\";\n" + RUNTIME + "\n" + "".join(parts) + """
// {categories, calculators}: what /api/calculators answers. compute(): what /api/calculators/<id> answers.
return {
  catalog: () => ({ categories: calculators.CATEGORIES, calculators: calculators.catalog() }),
  compute(id, values) {
    try {
      return calculators.compute(id, JSON.parse(JSON.stringify(values)));
    } catch (e) {
      if (e instanceof calculators.CalcError) throw new Error(e.message);
      throw new Error("These values can't be calculated: please check them.");
    }
  },
};
})();
if (typeof module !== "undefined") module.exports = MedCalc;
""")


OFFLINE_FILES = ["offline.html", "style.css", "calc-engine.js", "calc.js", "offline.js", "icons/icon-192.png"]


def offline_page():
    """The calculators' own markup and icons from index.html, on a page that needs no server."""
    index = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()
    view = re.search(r'<section id="view-calc".*?</section>', index, re.S).group(0)
    panels = view[view.index('<div id="calc-list-view"'):view.rindex("</section>")].rstrip()
    js = open(os.path.join(WEB, "calc.js"), encoding="utf-8").read()
    used = set(re.findall(r'\bic\("([\w-]+)"', js)) | set(re.findall(r'href="#i-([\w-]+)"', panels)) | {"calculator"}
    symbols = {m.group(1): m.group(0) for m in re.finditer(r'<symbol id="i-([\w-]+)".*?</symbol>', index, re.S)}
    return f"""<!DOCTYPE html>
<!-- GENERATED by build_offline.py from index.html: shown by the service worker when there is no connection. -->
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Medical Toolkit</title>
<link rel="stylesheet" href="/webapp/style.css">
</head>
<body class="is-web is-offline">
<svg style="display:none" aria-hidden="true">{"".join(symbols[n] for n in sorted(used))}</svg>
<section id="view-calc" class="view">
  <header class="topbar shelf-topbar"><h1><svg class="ic" aria-hidden="true"><use href="#i-calculator"/></svg> Calculators</h1></header>
  <div class="panel offline-note"><p><strong>You're offline.</strong> The calculators work without internet. Your books, Ask and drug
    checks need a connection.</p><button id="offline-retry" class="btn secondary">Try again</button></div>
  {panels}
</section>
<script src="/webapp/calc-engine.js"></script>
<script src="/webapp/offline.js"></script>
<script src="/webapp/calc.js"></script>
</body>
</html>
"""


def build():
    def write(name, text):
        with open(os.path.join(WEB, name), "w", encoding="utf-8") as f:
            f.write(text)
    write("calc-engine.js", engine())
    write("offline.html", offline_page())
    h = hashlib.sha256()
    for name in OFFLINE_FILES:
        with open(os.path.join(WEB, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read())
    path = os.path.join(WEB, "sw.js")
    sw = open(path, encoding="utf-8").read()
    new, n = re.subn(r'const VERSION = "[0-9a-f]*";', f'const VERSION = "{h.hexdigest()[:12]}";', sw)
    assert n == 1
    new, n = re.subn(r"const FILES = \[.*?\];", "const FILES = [" + ", ".join(f'"{x}"' for x in OFFLINE_FILES) + "];", new)
    assert n == 1
    write("sw.js", new)


if __name__ == "__main__":
    build()
    print("webapp/calc-engine.js, offline.html and sw.js written")

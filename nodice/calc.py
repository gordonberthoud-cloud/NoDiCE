"""A small, safe calculator for the Convert tab.

Only arithmetic: numbers, + - * / // % ** (or ^), brackets, a few maths
functions and constants, and `ans` (the last result). Nothing else is
evaluated, so typing anything else can't run code.
"""

import ast
import math
import operator

_BIN = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}

FUNCS = {
    "sqrt": math.sqrt, "abs": abs, "round": round, "min": min, "max": max,
    "sin": lambda x: math.sin(math.radians(x)), "cos": lambda x: math.cos(math.radians(x)),
    "tan": lambda x: math.tan(math.radians(x)), "log": math.log10, "ln": math.log,
    "exp": math.exp, "floor": math.floor, "ceil": math.ceil,
}
CONSTS = {"pi": math.pi, "e": math.e}


class CalcError(ValueError):
    pass


def _tidy(text):
    """Accept the symbols people type: ^ for power, × and ÷."""
    return text.replace("^", "**").replace("×", "*").replace("÷", "/")


def evaluate(text, ans=0.0):
    """The value of `text`, or CalcError with a plain reason."""
    expr = _tidy((text or "").strip())
    if not expr:
        raise CalcError("Type a sum, e.g. 12.9 * 6520 / 120000")
    if len(expr) > 300:
        raise CalcError("That's too long.")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise CalcError("Can't read that sum.") from None
    names = dict(CONSTS, ans=ans)

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
                and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(b) > 1000:
                    raise CalcError("Power too big.")
                r = float(a) ** b           # floats: a huge power overflows, never hangs
                if isinstance(r, complex):
                    raise CalcError("No real answer.")
                return r
            return _BIN[type(node.op)](a, b)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in FUNCS and not node.keywords):
            return FUNCS[node.func.id](*[ev(a) for a in node.args])
        raise CalcError("Only numbers, + - * / ^ ( ), and sqrt/log/ln/sin/cos/tan/abs/round/min/max.")

    try:
        out = float(ev(tree))
    except CalcError:
        raise
    except ZeroDivisionError:
        raise CalcError("Divide by zero.") from None
    except OverflowError:
        raise CalcError("Too big.") from None
    except (ValueError, TypeError) as exc:
        raise CalcError(f"Can't work that out ({exc}).") from None
    if out != out:
        raise CalcError("No real answer.")
    if math.isinf(out):
        raise CalcError("Too big.")
    return out


def fmt(x):
    """A result as a person would write it."""
    if x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return f"{x:.10g}"

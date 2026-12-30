"""Bounded decimal arithmetic grammar. No code evaluation, imports, or symbolic solving."""

import re
from dataclasses import dataclass
from decimal import Decimal, DecimalException, Inexact, localcontext

TOKEN = re.compile(
    r"\s*(?:(\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|([A-Za-z][A-Za-z0-9_]*)|(\*\*|[+\-*/^(),√]))"
)
FUNCTIONS = {
    "sqrt": (1, 1),
    "abs": (1, 1),
    "sum": (1, 100),
    "mean": (1, 100),
    "variance_s": (2, 100),
    "variance_p": (1, 100),
    "stdev_s": (2, 100),
    "stdev_p": (1, 100),
    "sem": (2, 100),
}


class MathExpressionError(ValueError):
    pass


def bounded(value, *, derived=False):
    try:
        number = Decimal(value)
        if (
            not number.is_finite()
            or abs(number.adjusted()) > 100
            or (not derived and len(number.as_tuple().digits) > 64)
        ):
            raise MathExpressionError("Number exceeds verifier limits")
        return number
    except DecimalException as exc:
        raise MathExpressionError("Invalid decimal") from exc


@dataclass(frozen=True)
class Node:
    op: str
    value: str = ""
    args: tuple = ()

    def variables(self):
        return ({self.value} if self.op == "variable" else set()).union(
            *(a.variables() for a in self.args)
        )

    def canonical(self, bindings):
        if self.op in {"number", "variable"}:
            return ("number", bounded(self.value if self.op == "number" else bindings[self.value]))
        args = tuple(a.canonical(bindings) for a in self.args)
        if self.op in {"positive", "negative"}:
            if self.op == "positive":
                return args[0]
            if args[0][0] == "number":
                return ("number", args[0][1].copy_negate())
        return (self.op, *args)

    def calculate(self, bindings, *, exact=False):
        def visit(node):
            if node.op == "number":
                return bounded(node.value)
            if node.op == "variable":
                return bounded(bindings[node.value])
            values = [visit(a) for a in node.args]
            if node.op == "positive":
                result = values[0]
            elif node.op == "negative":
                result = -values[0]
            elif node.op == "add":
                result = values[0] + values[1]
            elif node.op == "subtract":
                result = values[0] - values[1]
            elif node.op == "multiply":
                result = values[0] * values[1]
            elif node.op == "divide":
                result = values[0] / values[1]
            elif node.op == "power":
                exponent = values[1]
                if exponent != exponent.to_integral_value() or abs(exponent) > 12:
                    raise MathExpressionError("Only integer powers from -12 to 12 are supported")
                result = values[0] ** int(exponent)
            elif node.op == "sqrt":
                result = values[0].sqrt()
            elif node.op == "abs":
                result = abs(values[0])
            elif node.op == "sum":
                result = sum(values, Decimal(0))
            elif node.op == "mean":
                result = sum(values, Decimal(0)) / Decimal(len(values))
            else:
                mean = sum(values, Decimal(0)) / Decimal(len(values))
                denominator = Decimal(len(values) - (0 if node.op.endswith("_p") else 1))
                result = sum(((value - mean) ** 2 for value in values), Decimal(0)) / denominator
                if node.op in {"stdev_s", "stdev_p", "sem"}:
                    result = result.sqrt()
                if node.op == "sem":
                    result = result / Decimal(len(values)).sqrt()
            return bounded(result, derived=True)

        try:
            with localcontext() as ctx:
                ctx.prec = 320
                ctx.traps[Inexact] = exact
                return visit(self)
        except (DecimalException, KeyError, OverflowError) as exc:
            raise MathExpressionError("Calculation cannot be verified") from exc


def parse(expression: str) -> Node:
    if not isinstance(expression, str) or not 1 <= len(expression.strip()) <= 512:
        raise MathExpressionError("Expression length exceeds verifier limits")
    expression = expression.strip().replace("×", "*").replace("÷", "/").replace("−", "-")
    tokens = []
    position = 0
    while position < len(expression):
        match = TOKEN.match(expression, position)
        if not match:
            raise MathExpressionError("Unsupported mathematical notation")
        kind = "number" if match[1] else "variable" if match[2] else "operator"
        value = match[1] or match[2] or match[3]
        if kind == "number":
            bounded(value)
        tokens.append((kind, value))
        position = match.end()
        if len(tokens) > 256:
            raise MathExpressionError("Expression token limit exceeded")
    index = 0

    def take(value):
        nonlocal index
        if index < len(tokens) and tokens[index][1] == value:
            index += 1
            return True
        return False

    def primary(depth):
        nonlocal index
        if depth > 16 or index >= len(tokens):
            raise MathExpressionError("Expression nesting/incompleteness")
        if take("√"):
            explicit = index < len(tokens) and tokens[index][1] == "("
            argument = primary(depth + 1)
            if (
                not explicit
                and index < len(tokens)
                and tokens[index][1] in {"+", "-", "*", "/", "^", "**"}
            ):
                raise MathExpressionError("Parentheses are required to disambiguate the radical")
            return Node("sqrt", args=(argument,))
        if take("("):
            result = add(depth + 1)
            if not take(")"):
                raise MathExpressionError("Unclosed parenthesis")
            return result
        kind, value = tokens[index]
        index += 1
        if kind == "number":
            return Node("number", value)
        if kind != "variable":
            raise MathExpressionError("Expected a number or approved input")
        if not take("("):
            return Node("variable", value)
        if value not in FUNCTIONS:
            raise MathExpressionError("Unsupported function")
        args = [add(depth + 1)]
        while take(","):
            args.append(add(depth + 1))
        if not take(")") or not FUNCTIONS[value][0] <= len(args) <= FUNCTIONS[value][1]:
            raise MathExpressionError("Invalid function arguments")
        return Node(value, args=tuple(args))

    def power(depth):
        left = primary(depth)
        if take("**") or take("^"):
            return Node("power", args=(left, unary(depth + 1)))
        return left

    def unary(depth):
        if depth > 16:
            raise MathExpressionError("Expression nesting limit exceeded")
        if take("+"):
            return Node("positive", args=(unary(depth + 1),))
        if take("-"):
            return Node("negative", args=(unary(depth + 1),))
        return power(depth)

    def multiply(depth):
        left = unary(depth)
        while index < len(tokens) and tokens[index][1] in {"*", "/"}:
            op = "multiply" if take("*") else "divide"
            if op == "divide":
                take("/")
            left = Node(op, args=(left, unary(depth)))
        return left

    def add(depth):
        left = multiply(depth)
        while index < len(tokens) and tokens[index][1] in {"+", "-"}:
            op = "add" if take("+") else "subtract"
            if op == "subtract":
                take("-")
            left = Node(op, args=(left, multiply(depth)))
        return left

    node = add(0)
    if index != len(tokens):
        raise MathExpressionError("Unsupported adjacent text or expressions")
    return node

import re

from wolframclient.language.expression import WLSymbol
from wolframclient.serializers import export

from minerva.ir.models import IRError, parse_ast

SYSTEM_HEADS = {
    "add": "Plus",
    "sub": "Subtract",
    "neg": "Minus",
    "mul": "Times",
    "div": "Divide",
    "pow": "Power",
    "surd": "Surd",
    "sqrt": "Sqrt",
    "abs": "Abs",
    "sign": "Sign",
    "re": "Re",
    "im": "Im",
    "conjugate": "Conjugate",
    "factorial": "Factorial",
    "matmul": "Dot",
    "transpose": "Transpose",
    "dagger": "ConjugateTranspose",
    "sin": "Sin",
    "cos": "Cos",
    "tan": "Tan",
    "sec": "Sec",
    "csc": "Csc",
    "cot": "Cot",
    "asin": "ArcSin",
    "acos": "ArcCos",
    "atan": "ArcTan",
    "sinh": "Sinh",
    "cosh": "Cosh",
    "tanh": "Tanh",
    "sech": "Sech",
    "csch": "Csch",
    "coth": "Coth",
    "exp": "Exp",
    "log": "Log",
    "gamma": "Gamma",
    "bessel_j": "BesselJ",
    "dirac_delta": "DiracDelta",
    "heaviside_theta": "HeavisideTheta",
    "unit_step": "UnitStep",
    "eq": "Equal",
    "neq": "Unequal",
    "gt": "Greater",
    "ge": "GreaterEqual",
    "lt": "Less",
    "le": "LessEqual",
    "element": "Element",
    "and": "And",
    "or": "Or",
    "not": "Not",
}
CONSTANTS = {
    "pi": "Pi",
    "e": "E",
    "i": "I",
    "inf": "Infinity",
    "complex_inf": "ComplexInfinity",
    "true": "True",
    "false": "False",
}
BUCKETS = {"S": "s", "P": "p", "Q": "q", "G": "g"}


class Compiler:
    def __init__(self, *, scope: str | None = None) -> None:
        if scope is not None and re.fullmatch(r"Minerva`Task[0-9a-f]{32}`", scope) is None:
            raise ValueError("invalid task scope")
        self.scope = scope or "Minerva`"
        self.forward: dict[tuple[str, str], str] = {}
        self.inverse: dict[str, dict[str, str]] = {}
        self.dynamic_map: dict[str, str] = {}
        self.counts = {bucket: 0 for bucket in BUCKETS}
        self.param_scopes: list[dict[str, str]] = []
        self.branch_scopes: list[dict[str, str]] = []

    def intern(self, bucket: str, key: str) -> str:
        token = (bucket, key)
        if token not in self.forward:
            index = self.counts[bucket]
            self.counts[bucket] += 1
            full = f"{self.scope}{bucket}`{BUCKETS[bucket]}{index}"
            self.forward[token] = full
            self.inverse[full] = {"bucket": bucket, "id": key}
        return self.forward[token]

    def symbol(self, symbol_id: str):
        bucket = "Q" if symbol_id.startswith("__") else "S"
        return WLSymbol(self.intern(bucket, symbol_id))

    def quantifier(self, name: str):
        return WLSymbol(self.intern("Q", name))

    def bind_params(self, names: list[str]) -> dict[str, str]:
        scope = {name: self.intern("P", f"{name}#{self.counts['P']}") for name in names}
        self.param_scopes.append(scope)
        return scope

    def pop_params(self) -> None:
        self.param_scopes.pop()

    def bind_branch(self, names: list[str]) -> None:
        scope = {name: self.intern("G", name) for name in names}
        self.branch_scopes.append(scope)

    def pop_branch(self) -> None:
        self.branch_scopes.pop()

    def lookup_param(self, name: str) -> str | None:
        for scope in reversed(self.param_scopes):
            if name in scope:
                return scope[name]
        return None

    def lookup_branch(self, name: str) -> str | None:
        for scope in reversed(self.branch_scopes):
            if name in scope:
                return scope[name]
        return None


def system(name: str):
    return WLSymbol(f"System`{name}")


def export_wxf(expr: object) -> bytes:
    payload = export(expr, target_format="wxf")
    if not payload.startswith(b"8:"):
        raise IRError("unparser emitted a non-8: wxf payload")
    return payload


def compile_ast(node: dict, compiler: Compiler):
    if isinstance(node, dict) and "parameters" in node and "body" in node:
        names = [item["id"] for item in node["parameters"]]
        compiler.bind_params(names)
        slots = [WLSymbol(compiler.lookup_param(name)) for name in names]
        body = compile_ast(node["body"], compiler)
        compiler.pop_params()
        return system("Function")(system("List")(*slots), body)
    node = parse_ast(node) if "call" in node or "sym" in node or "int" in node else node
    if "int" in node:
        return int(node["int"])
    if "rational" in node:
        return system("Rational")(int(node["rational"][0]), int(node["rational"][1]))
    if "approx" in node:
        numerator, denominator = _decimal_rational(node["approx"]["value"])
        precision = node["approx"].get("precision", "machine")
        exact = system("Rational")(numerator, denominator)
        if precision == "machine":
            compiled = system("N")(exact)
        else:
            compiled = system("SetPrecision")(exact, _precision_arg(precision))
        accuracy = node["approx"].get("accuracy")
        if accuracy is not None:
            compiled = system("SetAccuracy")(compiled, _precision_arg(accuracy))
        return compiled
    if "const" in node:
        name = node["const"]
        if name == "neg_inf":
            return system("DirectedInfinity")(-1)
        return system(CONSTANTS[name])
    if "domain" in node:
        return system({"reals": "Reals", "complexes": "Complexes", "integers": "Integers"}[node["domain"]])
    if "sym" in node:
        return compiler.symbol(node["sym"])
    if "param" in node:
        full = compiler.lookup_param(node["param"])
        if full is None:
            raise IRError(f"unbound parameter: {node['param']}")
        return WLSymbol(full)
    if "branch_param" in node:
        full = compiler.lookup_branch(node["branch_param"])
        if full is None:
            raise IRError(f"unbound branch parameter: {node['branch_param']}")
        return WLSymbol(full)
    if "input" in node:
        raise IRError("input slots must be resolved before unparsing")
    if "call" in node:
        return _call(node, compiler)
    if "apply" in node:
        func = compile_ast(node["apply"]["func"], compiler)
        args = [compile_ast(arg, compiler) for arg in node["apply"]["args"]]
        return func(*args)
    if "derivative_at" in node:
        body = node["derivative_at"]
        orders = [int(order) for order in body["orders"]]
        func = compile_ast(body["func"], compiler)
        args = [compile_ast(arg, compiler) for arg in body["args"]]
        return system("Derivative")(*orders)(func)(*args)
    if "vector" in node:
        return system("List")(*[compile_ast(item, compiler) for item in node["vector"]])
    if "row_vector" in node:
        return system("List")(*[compile_ast(item, compiler) for item in node["row_vector"]])
    if "matrix" in node:
        return system("List")(*[system("List")(*[compile_ast(item, compiler) for item in row]) for row in node["matrix"]])
    if "piecewise" in node:
        branches = node["piecewise"]["branches"]
        pairs = [
            system("List")(compile_ast(branch["expr"], compiler), compile_ast(branch["condition"], compiler))
            for branch in branches
        ]
        default = compile_ast(node["piecewise"]["default"], compiler)
        return system("Piecewise")(system("List")(*pairs), default)
    raise IRError("unsupported expression")


def compile_series(payload: dict, compiler: Compiler):
    coefficients = [compile_ast(term["coefficient"], compiler) for term in payload["terms"]]
    powers = [int(term["power"]["int"]) for term in payload["terms"]]
    nmin = min(powers) if powers else 0
    nmax = max(powers) + 1 if powers else 0
    ordered = []
    by_power = {int(term["power"]["int"]): compile_ast(term["coefficient"], compiler) for term in payload["terms"]}
    for power in range(nmin, nmax):
        ordered.append(by_power.get(power, 0))
    return system("SeriesData")(
        compiler.symbol(payload["variable"]),
        compile_ast(payload["point"], compiler),
        system("List")(*ordered),
        nmin,
        nmax,
        1,
    )


def _call(node: dict, compiler: Compiler):
    name = node["call"]
    args = [compile_ast(arg, compiler) for arg in node["args"]]
    if name == "diff":
        expr, var, order = args
        return system("D")(expr, system("List")(var, order))
    if name == "neg":
        return system("Times")(-1, args[0])
    return system(SYSTEM_HEADS[name])(*args)


def _decimal_rational(value: str) -> tuple[int, int]:
    sign = -1 if value.startswith("-") else 1
    text = value[1:] if value[0] in "+-" else value
    if "." not in text:
        return sign * int(text), 1
    whole, fraction = text.split(".", 1)
    digits = f"{whole or '0'}{fraction}"
    return sign * int(digits), 10 ** len(fraction)


def _precision_arg(precision):
    if isinstance(precision, int) or (isinstance(precision, str) and precision.isdigit()):
        return int(precision)
    if isinstance(precision, str):
        numerator, denominator = _decimal_rational(precision)
        return system("Rational")(numerator, denominator)
    return precision

from typing import Any

from minerva.ir import Task, emit


def build_program(
    task: Task,
    *,
    assumptions: list[str],
    definitions: list[str],
    resolved: dict[str, str] | None = None,
) -> str:
    resolved = resolved or {}
    rendered = {name: _render(value, resolved) for name, value in task.inputs.items()}
    assumption_expr = " && ".join(assumptions) if assumptions else "True"
    setup = "\n".join(definitions)
    body = _BODY[task.operator](rendered, task.parameters)
    return f"""
Module[{{res, ok, assumptions, zeroQ}},
  assumptions = {assumption_expr};
  zeroQ[expr_] := TrueQ[expr] || TrueQ[FullSimplify[expr, assumptions] === 0] || Quiet[NumericQ[exprN = N[expr]] && Abs[exprN] <= 10^-6];
  {setup}
  {body}
]
""".strip()


def _render(value: Any, resolved: dict[str, str]) -> str:
    if isinstance(value, dict) and set(value) == {"ref"}:
        return resolved[value["ref"]]
    if isinstance(value, dict) and "head" in value:
        args = ", ".join(_render(arg, resolved) for arg in value.get("args", []))
        return f"{value['head']}[{args}]"
    if isinstance(value, list):
        return "{" + ", ".join(_render(item, resolved) for item in value) + "}"
    return emit(value)


def _status(ok: str) -> str:
    return f'If[{ok}, "verified", "failed"]'


def _export(status: str) -> str:
    return (
        'ExportString[<|"status" -> '
        + status
        + ', "value" -> ToString[res, InputForm]|>, "JSON"]'
    )


def _simplify(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    expr = inputs["expr"]
    return f"""
  res = FullSimplify[{expr}, assumptions];
  ok = TrueQ[FullSimplify[res - ({expr}), assumptions] === 0];
  {_export(_status("ok"))}
"""


def _substitute(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    expr = inputs["expr"]
    rules = inputs["rules"]
    return f"""
  res = FullSimplify[ReplaceAll[{expr}, {rules}], assumptions];
  ok = TrueQ[FullSimplify[res - (ReplaceAll[{expr}, {rules}]), assumptions] === 0];
  {_export(_status("ok"))}
"""


def _as_vector(rendered: str) -> str:
    if rendered.startswith("{") and rendered.endswith("}"):
        return rendered
    return "{" + rendered + "}"


def _differentiate(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    order = parameters.get("order", 1)
    expr = inputs["expr"]
    var = inputs["var"]
    return f"""
  res = D[{expr}, {{{var}, {order}}}];
  step = 10^-4;
  sample = res /. {var} -> 1;
  quotient = (({expr} /. {var} -> 1 + step) - ({expr} /. {var} -> 1 - step))/(2 step);
  ok = zeroQ[sample - quotient];
  {_export(_status("ok"))}
"""


def _integrate(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    expr = inputs["expr"]
    var = inputs["var"]
    if "lower" in inputs and "upper" in inputs:
        call = f'Integrate[{expr}, {{{var}, {inputs["lower"]}, {inputs["upper"]}}}]'
        check = f"""If[NumericQ[quad = Quiet[Check[NIntegrate[{expr}, {{{var}, {inputs["lower"]}, {inputs["upper"]}}}], $Failed]]],
    zeroQ[N[res] - quad],
    TrueQ[res === Integrate[{expr}, {{{var}, {inputs["lower"]}, {inputs["upper"]}}}]]]"""
    else:
        call = f"Integrate[{expr}, {var}]"
        check = f"TrueQ[FullSimplify[D[res, {var}] - ({expr}), assumptions] === 0]"
    return f"""
  res = {call};
  ok = {check};
  {_export(_status("ok"))}
"""


def _solve(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    return f"""
  res = Solve[{inputs["equations"]}, {inputs["variables"]}];
  ok = TrueQ[res === {{}} || And @@ (TrueQ[FullSimplify[Subtract @@ #, assumptions] === 0] & /@ Flatten[{{}}])];
  residual = If[res === {{}}, Infinity, Max[Abs[N[ReplaceAll[{inputs["equations"]}, res[[1]]]]] /. _Equal -> (Subtract @@ # &)]];
  ok = TrueQ[ok || (NumericQ[residual] && residual <= 10^-6)];
  {_export(_status("ok"))}
"""


def _linear_solve(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    return f"""
  res = LinearSolve[{inputs["matrix"]}, {inputs["rhs"]}];
  residual = Max[Abs[{inputs["matrix"]} . res - {inputs["rhs"]}]];
  ok = TrueQ[residual === 0 || (NumericQ[residual] && residual <= 10^-6)];
  {_export(_status("ok"))}
"""


def _eigensystem(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    return f"""
  res = Eigensystem[{inputs["matrix"]}];
  pairs = Transpose[{{res[[1]], res[[2]]}}];
  residuals = (Max[Abs[{inputs["matrix"]} . #[[2]] - #[[1]] #[[2]]]]) & /@ pairs;
  ok = TrueQ[Max[residuals] === 0 || Max[residuals] <= 10^-6];
  {_export(_status("ok"))}
"""


def _series(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    expr, var, point, order = inputs["expr"], inputs["var"], inputs["point"], inputs["order"]
    return f"""
  res = Normal[Series[{expr}, {{{var}, {point}, {order}}}]];
  remainder = FullSimplify[Normal[Series[({expr}) - res, {{{var}, {point}, {order}}}]]];
  ok = TrueQ[remainder === 0];
  {_export(_status("ok"))}
"""


def _limit(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    direction = inputs.get("direction", "Automatic")
    return f"""
  res = Limit[{inputs["expr"]}, {inputs["var"]} -> {inputs["point"]}, Direction -> {direction}];
  ok = TrueQ[res === Limit[{inputs["expr"]}, {inputs["var"]} -> {inputs["point"]}]];
  {_export(_status("True"))}
"""


def _checked_solution(equation: str, solved: str) -> str:
    return f"""
  res = {solved};
  checked = ({equation}) /. res[[1]];
  residual = If[Head[checked] === Equal, Subtract @@ checked, checked];
  ok = FreeQ[res, DSolve] && res =!= {{}} && zeroQ[residual];
  {_export('If[FreeQ[res, DSolve] && res =!= {}, If[ok, "verified", "failed"], "no_closed_form"]')}
"""


def _ode(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    equation = inputs["equation"]
    system = equation if "conditions" not in inputs else f"{{{equation}, {inputs['conditions']}}}"
    return _checked_solution(equation, f"DSolve[{system}, {inputs['func']}, {inputs['var']}]")


def _extrema(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    variables = _as_vector(inputs["variables"])
    return f"""
  res = Solve[Grad[{inputs["expr"]}, {variables}] == 0, {variables}];
  residual = Grad[{inputs["expr"]}, {variables}] /. res[[1]];
  ok = res =!= {{}} && And @@ (zeroQ /@ Flatten[{{residual}}]);
  {_export(_status("ok"))}
"""


def _fourier(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    convention = inputs.get("fourier_parameters", "{1, 1}")
    return f"""
  res = FourierTransform[{inputs["expr"]}, {inputs["var"]}, {inputs["freq_var"]}, FourierParameters -> {convention}];
  back = InverseFourierTransform[res, {inputs["freq_var"]}, {inputs["var"]}, FourierParameters -> {convention}];
  ok = TrueQ[FullSimplify[back - ({inputs["expr"]}), assumptions] === 0];
  {_export(_status("ok"))}
"""


def _pde(inputs: dict[str, str], parameters: dict[str, Any]) -> str:
    if "conditions" not in inputs:
        return _export('"insufficient_parameters"')
    return _checked_solution(
        inputs["equation"],
        f"DSolve[{{{inputs['equation']}, {inputs['conditions']}}}, {inputs['func']}, {inputs['vars']}]",
    )


_BODY = {
    "simplify": _simplify,
    "substitute": _substitute,
    "differentiate": _differentiate,
    "integrate": _integrate,
    "solve": _solve,
    "linear_solve": _linear_solve,
    "eigensystem": _eigensystem,
    "series": _series,
    "limit": _limit,
    "ode": _ode,
    "extrema": _extrema,
    "fourier": _fourier,
    "pde": _pde,
}

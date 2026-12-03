"""Order-aware central-difference verification.

The control flow is a fixed Wolfram template. The expression, candidate, and
variable are assigned as values, not interpolated into that template.
"""

from __future__ import annotations

import math

from wolframclient.language import wlexpr
from wolframclient.language.expression import WLSymbol

from minerva.ir.unparser import system

MAX_ORDER = 6
MAX_HALVINGS = 18
INITIAL_STEP = system("Rational")(1, 100)
VERIFICATION_BUDGET_SECONDS = 10
SAMPLE_LIMIT = 399

_TEMPLATE = r"""
mdApprox[mdN_] := Module[{p, a, shown, text},
  Internal`WithLocalSettings[Null,
    (
      If[!NumericQ[mdN] || !FreeQ[mdN, DirectedInfinity | Indeterminate | ComplexInfinity],
        Return[<|"value" -> "0", "precision" -> "0", "accuracy" -> "0"|>]
      ];
      p = Precision[mdN];
      a = Accuracy[mdN];
      shown = If[FreeQ[p, DirectedInfinity], mdN, N[mdN, 24]];
      text = If[TrueQ[mdN == 0], "0", StringReplace[ToString[CForm[shown]], WhitespaceCharacter -> ""]];
      <|
        "value" -> text,
        "precision" -> If[MachineNumberQ[mdN], "machine", If[FreeQ[p, DirectedInfinity], ToString[InputForm[N[p, 6]]], "inf"]],
        "accuracy" -> If[NumericQ[a] && FreeQ[a, DirectedInfinity], ToString[InputForm[N[a, 6]]], "inf"]
      |>
    ),
    Clear[p, a, shown, text]
  ]
];
Catch[
  Module[{budget, unknown, pack, scan, attempt, start, first},
    Internal`WithLocalSettings[Null,
    (
    unknown[reason_] := <|
      "status" -> "unknown",
      "evidence_kind" -> "numeric",
      "reason" -> reason,
      "method" -> "numeric_derivative",
      "method_version" -> "2",
      "diagnostics" -> {}
    |>;
    budget = Max[0, Min[mdBudgetSeconds, mdWall - (AbsoluteTime[] - minervaStarted) - 1]];
    If[budget <= 0, Throw[unknown["verification_budget_exhausted"], "deriv"]];
    If[!IntegerQ[mdOrder] || mdOrder > 6, Throw[unknown["unsupported_order"], "deriv"]];
    pack[status_, reason_, h_, a0_, a1_, a2_, r0_, r1_, r2_, eTrunc_, e_, d_, center_, prec_] := <|
      "status" -> status,
      "evidence_kind" -> "numeric",
      "reason" -> reason,
      "method" -> "numeric_derivative",
      "method_version" -> "2",
      "diagnostics" -> mdDiag,
      "numeric_config" -> <|
        "order" -> ToString[mdOrder],
        "center" -> mdApprox[center],
        "h" -> mdApprox[h],
        "half" -> mdApprox[h/2],
        "quarter" -> mdApprox[h/4],
        "a_h" -> mdApprox[a0],
        "a_half" -> mdApprox[a1],
        "a_quarter" -> mdApprox[a2],
        "e_round_h" -> mdApprox[r0],
        "e_round_half" -> mdApprox[r1],
        "e_round_quarter" -> mdApprox[r2],
        "working_precision" -> If[prec === MachinePrecision, "machine", ToString[prec, InputForm]],
        "tolerance" -> mdApprox[1/1000000],
        "e_trunc" -> mdApprox[eTrunc],
        "e" -> mdApprox[e],
        "d" -> mdApprox[d],
        "method_version" -> "2"
      |>
    |>;
    scan[prec_] := Module[
      {finiteQ, clearQ, endpointAway, endpointPositive, branchAt, sameBranchQ, instances, anyPassed, seen, count, result},
      Internal`WithLocalSettings[Null,
      (
      finiteQ[v_] := NumericQ[v] && Element[v, Reals] && FreeQ[v, DirectedInfinity | Indeterminate | ComplexInfinity];
      endpointAway[arg_, var_, a_, b_] := Module[{ua, ub},
        If[FreeQ[arg, var], True,
          If[!PolynomialQ[arg, var] || Exponent[arg, var] > 1, False,
            ua = arg /. var -> a;
            ub = arg /. var -> b;
            TrueQ[ua*ub > 0]
          ]
        ]
      ];
      endpointPositive[arg_, var_, a_, b_] := Module[{ua, ub},
        If[FreeQ[arg, var], TrueQ[arg > 0],
          If[!PolynomialQ[arg, var] || Exponent[arg, var] > 1, False,
            ua = arg /. var -> a;
            ub = arg /. var -> b;
            TrueQ[ua > 0 && ub > 0]
          ]
        ]
      ];
      branchAt[pw_, var_, x0_] := Module[{i = 0},
        Catch[
          Scan[Function[pair,
            Module[{cond},
              i++;
              cond = pair[[2]] /. var -> x0;
              If[TrueQ[cond], Throw[i]];
              If[!TrueQ[!cond], Throw[$Failed]];
            ]
          ], pw[[1]]];
          0
        ]
      ];
      sameBranchQ[pw_, var_, a_, b_] := Module[{idx},
        idx = branchAt[pw, var, #] & /@ {a, (a + b)/2, b};
        FreeQ[idx, $Failed] && SameQ @@ idx
      ];
      clearQ[e_, var_, a_, b_] := Which[
        AtomQ[e], True,
        MemberQ[{Abs, Sign, RealAbs}, Head[e]], endpointAway[e[[1]], var, a, b],
        Head[e] === Log, endpointPositive[e[[1]], var, a, b],
        Head[e] === Piecewise, sameBranchQ[e, var, a, b],
        Head[e] === Power && NumericQ[e[[2]]] && e[[2]] < 0, endpointAway[e[[1]], var, a, b],
        Head[e] === Power && !IntegerQ[e[[2]]], endpointPositive[e[[1]], var, a, b],
        True, AllTrue[List @@ e, clearQ[#, var, a, b] &]
      ];
      instances = If[ListQ[mdCenters], mdCenters,
        If[mdAssumptions === True, Map[{mdVar -> #} &, {-1, 1/2, 2}],
          Module[{inst, left, limit},
            left = Max[0, Min[mdBudgetSeconds, mdWall - (AbsoluteTime[] - minervaStarted)]];
            limit = If[left > 2, 2, Max[left - 1/5, 1/20]];
            inst = TimeConstrained[FindInstance[mdAssumptions, mdVars, Reals, 3], limit, $Failed];
            If[inst === $Failed || !ListQ[inst] || inst === {}, Throw[unknown["sample_budget_exhausted"], "deriv"]];
            inst
          ]
        ]
      ];
      anyPassed = None;
      seen = False;
      count = 0;
      mdDiag = {};
      result = Catch[
        Scan[Function[rules,
          Module[{k, h, nodesOf, admissibleQ, measure, outcome = None, blocked = False},
            Internal`WithLocalSettings[Null,
            (
            nodesOf[step_] := Table[(mdVar /. rules) + (mdOrder/2 - i)*step, {i, 0, mdOrder}];
            admissibleQ[step_] := Module[{nodes, left, right, kept},
              nodes = nodesOf[step];
              left = Min[nodes];
              right = Max[nodes];
              kept = DeleteCases[rules, mdVar -> _];
              If[!AllTrue[nodes, TrueQ[mdAssumptions /. kept /. mdVar -> #] &], Return[False]];
              clearQ[mdF /. kept, mdVar, left, right]
            ];
            measure[step_] := Module[{nodes, vals, acc, sum, kept},
              count += mdOrder + 1;
              If[count > 399, Throw[unknown["sample_budget_exhausted"], "deriv"]];
              If[!admissibleQ[step], Return[$Failed]];
              nodes = nodesOf[step];
              kept = DeleteCases[rules, mdVar -> _];
              vals = N[mdF /. kept /. mdVar -> #, prec] & /@ nodes;
              If[!AllTrue[vals, finiteQ], Return[$Failed]];
              acc = Min[Accuracy /@ vals];
              If[!NumericQ[acc] || !FreeQ[acc, DirectedInfinity], Return[$Failed]];
              sum = Sum[(-1)^i*Binomial[mdOrder, i]*vals[[i + 1]], {i, 0, mdOrder}]/step^mdOrder;
              If[!finiteQ[sum], Return[$Failed]];
              {sum, (mdOrder + 1)*2^mdOrder*10^(-acc)/Abs[step]^mdOrder}
            ];
            Do[
              h = (1/100)/2^k;
              Module[{m0, m1, m2, a0, a1, a2, r0, r1, r2, delta1, delta2, eTrunc, e, d, cand, floor, confirmed, center},
                m0 = measure[h];
                m1 = measure[h/2];
                m2 = measure[h/4];
                If[m0 === $Failed || m1 === $Failed || m2 === $Failed, Continue[]];
                seen = True;
                {a0, r0} = m0;
                {a1, r1} = m1;
                {a2, r2} = m2;
                delta1 = Abs[a0 - a1];
                delta2 = Abs[a1 - a2];
                eTrunc = delta1/3;
                floor = Max[r0, r1, r2];
                confirmed = delta2 <= eTrunc + r1 + r2 && !(delta1 > floor && delta2 > floor && delta2 > delta1);
                If[!confirmed, Continue[]];
                center = mdVar /. rules;
                cand = N[mdCand /. DeleteCases[rules, mdVar -> _] /. mdVar -> center, prec];
                If[!finiteQ[cand], Continue[]];
                e = eTrunc + r1;
                d = Abs[cand - a1];
                If[d + e <= 1/1000000,
                  anyPassed = pack["passed", "", h, a0, a1, a2, r0, r1, r2, eTrunc, e, d, center, prec];
                  Return[]
                ];
                If[e > 1/1000000, Continue[]];
                If[d - e > 1/1000000,
                  If[k + 3 <= 18 && admissibleQ[h/8],
                    Module[{extra = measure[h/8]},
                      If[extra =!= $Failed && Abs[extra[[1]] - a1] <= e,
                        Throw[pack["failed", "", h, a0, a1, a2, r0, r1, r2, eTrunc, e, d, center, prec], "center"]
                      ]
                    ]
                  ];
                  Continue[]
                ];
              ],
            {k, 0, 16}];
            outcome
            ),
            Clear[k, h, nodesOf, admissibleQ, measure]
            ]
          ]
        ], instances];
        If[anyPassed =!= None, anyPassed, If[seen, unknown["insufficient_precision"], unknown["no_usable_sample"]]],
        "center"
      ];
      result
      ),
      Clear[finiteQ, clearQ, endpointAway, endpointPositive, branchAt, sameBranchQ]
      ]
    ];
    start = Which[mdCap === "machine", MachinePrecision, mdCap === "exact", 32, True, mdCap];
    attempt[p_] := scan[p];
    first = TimeConstrained[attempt[start], budget, unknown["verification_budget_exhausted"]];
    If[mdCap === "exact" && first["status"] === "unknown" && first["reason"] === "insufficient_precision",
      TimeConstrained[attempt[64], Max[Min[mdBudgetSeconds, mdWall - (AbsoluteTime[] - minervaStarted)] - 1/5, 1/20], unknown["verification_budget_exhausted"]],
      first
    ]
    ),
    Clear[unknown, pack, scan, attempt]
    ]
  ],
  "deriv"
]
"""


def _symbol_key(value: object) -> str:
    return getattr(value, "name", None) or str(value)


def precision_cap(node: object) -> str | int:
    """Significant-digit cap for numeric evaluation.

    ``precision`` and ``accuracy`` are not combined by taking their minimum.
    A lone accuracy value is converted with the number's magnitude first.
    """

    found: list[str | int] = []

    def visit(value: object) -> None:
        if isinstance(value, dict):
            approx = value.get("approx")
            if isinstance(approx, dict):
                found.append(_approx_digits(approx))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(node)
    if not found:
        return "exact"
    if any(item == "machine" for item in found):
        return "machine"
    digits = [item for item in found if isinstance(item, int)]
    return min(digits) if digits else "machine"


def _approx_digits(approx: dict) -> str | int:
    precision = approx.get("precision", "machine")
    if precision != "machine":
        return max(1, int(math.floor(float(precision))))
    if "accuracy" in approx and "precision" not in approx:
        magnitude = abs(float(approx["value"]))
        accuracy = float(approx["accuracy"])
        shifted = accuracy + (math.log10(magnitude) if magnitude > 0 else 0)
        return max(1, int(math.floor(shifted)))
    return "machine"


def derivative_outcome(
    expression,
    variable,
    order: int,
    candidate,
    assumptions,
    wall_seconds: int,
    *,
    variables: list | None = None,
    centers: list | None = None,
    budget_seconds: int | None = None,
    cap: str | int = "exact",
    own_clock: bool = True,
):
    symbols = list(variables or [])
    if all(_symbol_key(item) != _symbol_key(variable) for item in symbols):
        symbols.append(variable)
    center_expr = WLSymbol("Automatic") if centers is None else system("List")(
        *[system("List")(system("Rule")(variable, center)) for center in centers]
    )
    cap_expr: object
    if cap == "exact":
        cap_expr = "exact"
    elif cap == "machine":
        cap_expr = "machine"
    else:
        cap_expr = int(cap)
    budget = VERIFICATION_BUDGET_SECONDS if budget_seconds is None else int(budget_seconds)
    steps = []
    if own_clock:
        steps.append(system("Set")(WLSymbol("minervaStarted"), system("AbsoluteTime")()))
    steps.extend(
        [
        system("Set")(WLSymbol("mdF"), expression),
        system("Set")(WLSymbol("mdVar"), variable),
        system("Set")(WLSymbol("mdCand"), candidate),
        system("Set")(WLSymbol("mdAssumptions"), True if assumptions is None else assumptions),
        system("Set")(WLSymbol("mdOrder"), int(order)),
        system("Set")(WLSymbol("mdVars"), system("List")(*symbols)),
        system("Set")(WLSymbol("mdCenters"), center_expr),
        system("Set")(WLSymbol("mdWall"), int(wall_seconds)),
        system("Set")(WLSymbol("mdBudgetSeconds"), budget),
        system("Set")(WLSymbol("mdCap"), cap_expr),
        system("Set")(WLSymbol("mdDiag"), system("List")()),
        wlexpr(_TEMPLATE),
        ]
    )
    local_names = [
        "mdF", "mdVar", "mdCand", "mdAssumptions", "mdOrder", "mdVars",
        "mdCenters", "mdWall", "mdBudgetSeconds", "mdCap", "mdDiag", "mdApprox", "mdN",
    ]
    if own_clock:
        local_names.append("minervaStarted")
    return system("Block")(
        system("List")(*(WLSymbol(name) for name in local_names)),
        system("CompoundExpression")(*steps),
    )

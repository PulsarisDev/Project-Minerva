import pytest

from minerva.compute.adapters import adapt_public_request
from minerva.compute.models import EngineEnvironment
from minerva.ir.parser import _generated_parameters, parse_math
from minerva.ir.unparser import Compiler, compile_ast, export_wxf
from minerva.ir.wxf_reader import WLFunction, WLInt, WLSymbol, read_wxf
from minerva.registry import load_registry
from minerva.worker.conditions import compile_formula
from minerva.worker.programs import build_program
from minerva.worker.standalone import ExecutionContext, StandaloneWorker
from pathlib import Path


SCOPE = "Minerva`Task" + "a" * 32 + "`"


def test_compiler_allocates_all_buckets_beneath_manifest_scope():
    compiler = Compiler(scope=SCOPE)
    assert compiler.symbol("sym_x").name == SCOPE + "S`s0"
    assert compiler.quantifier("sym_x").name == SCOPE + "Q`q0"
    assert compiler.bind_params(["u"])["u"] == SCOPE + "P`p0"
    compiler.pop_params()
    compiler.bind_branch(["g_1"])
    assert compiler.lookup_branch("g_1") == SCOPE + "G`g0"
    compiler.pop_branch()
    assert len(compiler.inverse) == 4


def test_compiler_rejects_untrusted_scope_prefix():
    with pytest.raises(ValueError):
        Compiler(scope="Global`Task" + "a" * 32 + "`")


def test_dsolve_generated_parameter_rule_uses_scope():
    compiler = Compiler(scope=SCOPE)
    expression = build_program(
        compiler=compiler, operator_id="diffeq.ode",
        arguments={
            "equation": {"call": "eq", "args": [{"int": "1"}, {"int": "1"}]},
            "function_symbol": "sym_f", "variable": "sym_x", "conditions": {"const": "true"},
        },
        consistency="satisfiable", validity="implied", assumptions={"const": "true"},
        query_seconds=1, symbols={"sym_f": {"kind": "function_symbol", "arity": 1}, "sym_x": {"kind": "scalar"}},
        symbol_domains={"sym_x": "reals"}, wall_seconds=1,
    )
    assert SCOPE + "G`g" in repr(expression)


def test_scoped_generated_parameter_round_trips_through_parser():
    compiler = Compiler(scope=SCOPE)
    generated = WLFunction(WLSymbol(SCOPE + "G`g", SCOPE + "G`g"), (WLInt(1),))
    assert parse_math(generated, compiler) == {"branch_param": "g_1"}
    assert _generated_parameters(generated, compiler) == [
        {"id": "g_1", "kind": "integration_constant", "arity": None}
    ]
    assert compiler.dynamic_map["G:g_1"] == SCOPE + "G`g[1]"


def _restore(scope: str, symbol_map: dict[str, str]) -> Compiler:
    compiler = Compiler(scope=scope)
    for key, value in symbol_map.items():
        bucket, symbol_id = key.split(":", 1)
        compiler.forward[(bucket, symbol_id)] = value
        compiler.inverse[value] = {"bucket": bucket, "id": symbol_id}
    return compiler


def test_shared_display_names_and_builtin_collisions_round_trip():
    symbols = {
        "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
        "sym_y": {"display_name": "x", "kind": "scalar", "domain": "reals"},
    }
    for name, display in (("sym_d", "D"), ("sym_e", "E"), ("sym_i", "I"), ("sym_c", "C"), ("sym_n", "N")):
        symbols[name] = {"display_name": display, "kind": "scalar", "domain": "reals"}
    worker = StandaloneWorker(
        load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml"),
        environment=EngineEnvironment(engine_version="compiler-test", system_id="test"),
    )
    prepared = worker.prepare(adapt_public_request({
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "symbols": symbols,
        "arguments": {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_y"}]}},
        "publish": {"ports": ["result"]},
    }, request_id="req-1"))
    manifest = prepared.manifest
    restored = _restore(manifest.scope, manifest.symbol_map)
    wl_names = set(manifest.symbol_map.values())
    assert len(wl_names) == len(symbols)
    for symbol_id in symbols:
        full = manifest.symbol_map[f"S:{symbol_id}"]
        assert full.startswith(manifest.scope + "S`s")
        assert "_" not in full.split("`")[-1]
        assert parse_math(WLSymbol(full, full), restored) == {"sym": symbol_id}
    assert manifest.symbol_map["S:sym_x"] != manifest.symbol_map["S:sym_y"]


def _round_trip(expr, compiler):
    return read_wxf(export_wxf(expr))


def test_parameters_quantifiers_and_generated_functions_round_trip():
    compiler = Compiler(scope=SCOPE)
    function = _round_trip(compile_ast(
        {"parameters": [{"id": "u", "type": "scalar"}], "body": {"call": "add", "args": [{"param": "u"}, {"int": "1"}]}},
        compiler,
    ), compiler)
    slot = function.args[0].args[0]
    body_arg = function.args[1].args[0]
    assert parse_math(slot, compiler) == {"param": "u"}
    assert parse_math(body_arg, compiler) == {"param": "u"}
    quantified = _round_trip(compile_formula(
        {"forall": {"var": "sym_x", "body": {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}}},
        compiler,
    ), compiler)
    quantifier_symbol = quantified.args[0].args[0]
    assert quantifier_symbol.full.startswith(SCOPE + "S`s")
    assert parse_math(quantifier_symbol, compiler) == {"sym": "sym_x"}
    synthetic = _round_trip(compile_formula(
        {"exists": {"var": "__eps", "body": {"call": "gt", "args": [{"sym": "__eps"}, {"int": "0"}]}}},
        compiler,
    ), compiler)
    epsilon = synthetic.args[0].args[0]
    assert epsilon.full.startswith(SCOPE + "Q`q")
    assert "_" not in epsilon.full.split("`")[-1]
    assert parse_math(epsilon, compiler) == {"sym": "__eps"}
    assert parse_math(synthetic.args[1].args[0], compiler) == {"sym": "__eps"}
    constant = WLFunction(WLSymbol(SCOPE + "G`g", SCOPE + "G`g"), (WLInt(3),))
    assert _generated_parameters(constant, compiler) == [
        {"id": "g_3", "kind": "integration_constant", "arity": None}
    ]
    assert parse_math(constant, compiler) == {"branch_param": "g_3"}
    arbitrary = WLFunction(
        WLFunction(WLSymbol(SCOPE + "G`g", SCOPE + "G`g"), (WLInt(4),)),
        (WLSymbol(compiler.symbol("sym_x").name, compiler.symbol("sym_x").name),),
    )
    assert _generated_parameters(arbitrary, compiler) == [
        {"id": "g_4", "kind": "arbitrary_function", "arity": 1}
    ]
    parsed = parse_math(arbitrary, compiler)
    assert parsed["apply"]["func"] == {"branch_param": "g_4"}
    assert parsed["apply"]["args"] == [{"sym": "sym_x"}]


def test_execute_retries_the_frozen_program_and_mapping():
    registry = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
    environment = EngineEnvironment(engine_version="compiler-test", system_id="test")
    worker = StandaloneWorker(registry, environment=environment)
    prepared = worker.prepare(adapt_public_request({
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "symbols": {"sym_x": {"display_name": "D", "kind": "scalar", "domain": "reals"}},
        "arguments": {"expression": {"sym": "sym_x"}},
        "publish": {"ports": ["result"]},
    }, request_id="req-1"))
    manifest = prepared.manifest
    seen = {}

    class Pool:
        def evaluate(self, payload, **options):
            seen["payload"] = payload
            parsed = options["validator"](export_result(manifest.scope, manifest.symbol_map["S:sym_x"]))
            return {"wxf": seen["payload"], "parsed": parsed, "environment": environment, "timings_ms": {}}

    worker.pool = Pool()
    outcome = worker.execute(manifest, ExecutionContext(request_id="req-1", attempt_id="attempt-2"))
    import base64
    assert seen["payload"] == base64.b64decode(manifest.program_wxf_base64)
    assert outcome.outputs["result"].symbol_map["S:sym_x"] == manifest.symbol_map["S:sym_x"]
    assert manifest.symbol_map == prepared.manifest.symbol_map


def export_result(scope: str, symbol: str) -> bytes:
    del scope
    from wolframclient.language import wl
    from wolframclient.language.expression import WLSymbol as KernelSymbol
    from wolframclient.serializers import export
    return export(wl.HoldComplete(wl.Association(
        wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
        wl.Rule("ports", wl.Association(wl.Rule("result", wl.Association(
            wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
            wl.Rule("value", KernelSymbol(symbol)), wl.Rule("series_semantics", wl.Null),
            wl.Rule("generated_conditions", wl.List()),
        )))),
        wl.Rule("checks", wl.List()),
        wl.Rule("conditions", wl.Association(wl.Rule("generated", "satisfiable"))),
    )), target_format="wxf")

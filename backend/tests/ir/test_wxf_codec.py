import pytest
from wolframclient.language import System, wl
from wolframclient.language.expression import WLSymbol
from wolframclient.serializers import export

from minerva.ir.display import render_ast, render_engine_summary
from minerva.ir.parser import parse_output, parse_transport
from minerva.ir.unparser import Compiler, compile_ast, compile_series, export_wxf
from minerva.ir.wxf_reader import WXFError, WXFLimits, assert_reconstructable, read_wxf, unwrap_transport


def _varint(value: int) -> bytes:
    pieces = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            pieces.append(byte | 0x80)
        else:
            pieces.append(byte)
            return bytes(pieces)


def test_system_hold_is_accepted_and_other_holds_are_rejected():
    held = export(wl.HoldComplete(2), target_format="wxf")
    assert unwrap_transport(read_wxf(held)).value == 2
    for payload in (
        export(2, target_format="wxf"),
        export(wl.HoldComplete(wl.HoldComplete(2)), target_format="wxf"),
        export(System.HoldComplete(2, 3), target_format="wxf"),
        export(wl.Global.HoldComplete(2), target_format="wxf"),
        b"8C:" + b"\x00",
    ):
        with pytest.raises(WXFError):
            unwrap_transport(read_wxf(payload))


def test_rule_and_rule_delayed_stay_distinct():
    payload = b"8:A\x02-s\x01aC\x01:s\x01bC\x02"
    association = read_wxf(payload)
    assert association.rules[0].delayed is False
    assert association.rules[1].delayed is True
    assert association.rules[0].lhs.full == "System`a"


def test_depth_node_and_array_limits_fail_before_allocation():
    nested = b"s\x01x"
    for _ in range(70):
        nested = b"f\x00" + nested
    with pytest.raises(WXFError, match="depth"):
        read_wxf(b"8:" + nested, WXFLimits(max_depth=8, max_nodes=100))
    wide = b"f" + _varint(60) + b"s\x01h" + b"C\x01" * 60
    with pytest.raises(WXFError, match="node"):
        read_wxf(b"8:" + wide, WXFLimits(max_nodes=10))
    huge = b"\xc1\x23" + _varint(1) + _varint(2_000_000)
    with pytest.raises(WXFError, match="array"):
        read_wxf(b"8:" + huge, WXFLimits(max_array_bytes=64))


def test_banned_symbol_cannot_be_reconstructed_and_root_is_not_whitelisted():
    run = read_wxf(export(WLSymbol("System`Run")(1), target_format="wxf"))
    with pytest.raises(WXFError, match="reconstruction"):
        assert_reconstructable(run)
    root = read_wxf(export(WLSymbol("System`Root")(1), target_format="wxf"))
    with pytest.raises(WXFError, match="reconstruction"):
        assert_reconstructable(root)


def test_symbol_round_trip_uses_isolated_contexts_and_preserves_exact_numbers():
    compiler = Compiler()
    expr = compile_ast(
        {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}, {"int": "1" + "0" * 40}, {"rational": ["1", "3"]}]},
        compiler,
    )
    parsed = parse_output(read_wxf(export_wxf(expr)), compiler)
    assert parsed["payload"]["call"] == "add"
    texts = [arg.get("int") or arg.get("sym") or arg.get("rational") for arg in parsed["payload"]["args"]]
    assert "sym_x" in texts
    assert "1" + "0" * 40 in texts
    assert ["1", "3"] in texts
    assert compiler.forward[("S", "sym_x")].startswith("Minerva`S`s")
    assert "_" not in compiler.forward[("S", "sym_x")].split("`")[-1]


def test_accuracy_is_compiled_as_set_accuracy_and_parsed_from_wxf():
    from minerva.ir.wxf_reader import WLFunction, read_wxf, symbol_full

    compiled = compile_ast({"approx": {"value": "1.25", "accuracy": "0"}}, Compiler())
    nodes: list[object] = []

    def walk(node: object) -> None:
        nodes.append(node)
        if isinstance(node, WLFunction):
            walk(node.head)
            for arg in node.args:
                walk(arg)

    walk(read_wxf(export_wxf(compiled)))
    assert any(isinstance(node, WLFunction) and symbol_full(node.head) == "System`SetAccuracy" for node in nodes)
    text = b"1.25``0"
    parsed = parse_output(read_wxf(b"8:R" + bytes((len(text),)) + text), Compiler())
    assert parsed["payload"]["approx"]["value"] == "1.25"
    assert parsed["payload"]["approx"]["accuracy"] == "0"


def test_bigreal_precision_is_preserved_as_text():
    text = b"1.25`16.5"
    payload = b"8:R" + bytes((len(text),)) + text
    parsed = parse_output(read_wxf(payload), Compiler())
    assert parsed["payload"]["approx"]["value"] == "1.25"
    assert parsed["payload"]["approx"]["precision"] == "16.5"


def test_series_round_trip_does_not_claim_analytic_taylor():
    compiler = Compiler()
    series = compile_series(
        {
            "variable": "sym_x",
            "point": {"int": "0"},
            "terms": [
                {"power": {"int": "0"}, "coefficient": {"int": "1"}},
                {"power": {"int": "1"}, "coefficient": {"sym": "sym_x"}},
            ],
        },
        compiler,
    )
    parsed = parse_output(read_wxf(export_wxf(series)), compiler)
    assert parsed["kind"] == "series"
    assert parsed["payload"]["series_semantics"] == "asymptotic_big_o"
    assert parsed["payload"]["terms"][1]["coefficient"]["sym"] == "sym_x"


def test_pure_function_solution_keeps_branch_parameters():
    from minerva.ir.parser import _solution_set

    compiler = Compiler()
    compiler.inverse["Minerva`S`s0"] = {"bucket": "S", "id": "sym_u"}
    compiler.inverse["Minerva`S`s1"] = {"bucket": "S", "id": "sym_x"}
    compiler.inverse["Minerva`S`s2"] = {"bucket": "S", "id": "sym_t"}
    solution = System.List(
        System.List(
            System.Rule(
                WLSymbol("Minerva`S`s0"),
                System.Function(
                    System.List(WLSymbol("Minerva`S`s1"), WLSymbol("Minerva`S`s2")),
                    WLSymbol("Minerva`G`g")(1)(WLSymbol("Minerva`S`s2")),
                ),
            )
        )
    )
    parsed = _solution_set(read_wxf(export(solution, target_format="wxf")), compiler)
    assignment = parsed["branches"][0]["assignments"][0]
    assert assignment["target"]["apply"]["func"]["sym"] == "sym_u"
    assert assignment["value"]["apply"]["func"]["branch_param"] == "g_1"
    assert parsed["branches"][0]["parameters"] == [{"id": "g_1", "kind": "arbitrary_function", "arity": 1}]


def test_solution_branch_keeps_its_condition():
    from minerva.ir.parser import _solution_set

    compiler = Compiler()
    compiler.inverse["Minerva`S`s0"] = {"bucket": "S", "id": "sym_x"}
    solution = System.List(
        System.List(
            System.Rule(
                WLSymbol("Minerva`S`s0"),
                System.ConditionalExpression(WLSymbol("Minerva`S`s0"), System.Greater(WLSymbol("Minerva`S`s0"), 0)),
            )
        )
    )
    parsed = _solution_set(read_wxf(export(solution, target_format="wxf")), compiler)
    assert parsed["branches"][0]["condition"]["call"] == "gt"
    assert parsed["branches"][0]["assignments"][0]["value"] == {"sym": "sym_x"}


def test_display_escapes_names_and_degrades_without_dropping_a_caller_result():
    rendered = render_ast({"sym": "sym_x"}, {"sym_x": {"display_name": "a_b$\\"}})
    assert r"\_" in rendered["latex"]
    assert r"\$" in rendered["latex"]
    assert "暂无预览" == render_ast({"call": "add"})["plain"]
    summary = render_engine_summary({"unmapped_heads": ["Root"], "content_hash": "abcdef123456"})
    assert "Root" in summary["plain"]
    assert summary["latex"] == "暂无预览"

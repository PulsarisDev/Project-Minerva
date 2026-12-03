"""Real Engine check for fixed task-scope removal.

Run inside the compute image, which has Wolfram Engine and the license mount:

    docker exec -i -u 999 minerva-compute-1 python3 - < backend/tests/runtime/test_engine_cleanup.py
"""

import os

try:
    import pytest
    pytestmark = pytest.mark.wolfram
except ImportError:
    pytest = None


def test_engine_cleanup_removes_only_the_task_scope():
    if os.environ.get("MINERVA_ENGINE_CLEANUP") != "1" and os.environ.get("MINERVA_ENGINE_CLEANUP_MAIN") != "1":
        if pytest is None:
            return
        pytest.skip("set MINERVA_ENGINE_CLEANUP=1 on a machine with Wolfram Engine")
    from wolframclient.evaluation import WolframLanguageSession
    from wolframclient.language import wl
    from wolframclient.language.expression import WLSymbol

    from minerva.runtime.wolfram_kernel import cleanup_expression

    scope = "Minerva`Task" + "ab" * 16 + "`"
    other = "Minerva`Task" + "cd" * 16 + "`"
    session = WolframLanguageSession(STARTUP_TIMEOUT=180)
    try:
        session.start()

        def symbol(name):
            return WLSymbol(name)

        session.evaluate(wl.CompoundExpression(
            wl.Set(symbol(scope + "S`s0"), 1),
            wl.Set(symbol(scope + "P`p0"), 2),
            wl.Set(symbol(scope + "Q`q0"), 3),
            wl.Set(symbol(scope + "G`g0"), 4),
            wl.Set(symbol(other + "S`s0"), 9),
            wl.Set(symbol("Global`minervaKeep"), 5),
        ))
        raw = bytes(session.evaluate(wl.BinarySerialize(wl.HoldComplete(wl.Root(2, 3)))))
        dynamic = {"G:g_1": scope + "G`g[1]"}
        assert raw.startswith(b"8:")
        try:
            cleanup_expression("Global`")
        except ValueError as exc:
            assert "scope" in str(exc)
        else:
            raise AssertionError("arbitrary prefix was accepted")
        assert session.evaluate(cleanup_expression(scope)) is True
        remaining = session.evaluate(wl.Join(
            wl.Names(scope + "*"), wl.Names(scope + "S`*"), wl.Names(scope + "P`*"),
            wl.Names(scope + "Q`*"), wl.Names(scope + "G`*"),
        ))
        assert list(remaining) == []
        assert session.evaluate(symbol(other + "S`s0")) == 9
        assert session.evaluate(symbol("Global`minervaKeep")) == 5
        restored = session.evaluate(wl.BinaryDeserialize(raw))
        assert restored.head.name.endswith("HoldComplete")
        assert restored.args[0].head.name.endswith("Root")
        assert dynamic["G:g_1"] == scope + "G`g[1]"
    finally:
        session.terminate()


if __name__ == "__main__":
    os.environ["MINERVA_ENGINE_CLEANUP_MAIN"] = "1"
    test_engine_cleanup_removes_only_the_task_scope()
    print("engine cleanup ok")

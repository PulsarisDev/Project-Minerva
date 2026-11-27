from minerva.ir.wxf_reader import WLFunction, WLSymbol, symbol_full


def render_ast(node: dict, symbols: dict | None = None) -> dict[str, str]:
    symbols = symbols or {}
    try:
        plain = _plain(node, symbols)
        latex = _latex(node, symbols)
        return {"plain": plain, "latex": latex}
    except Exception:
        return {"plain": "暂无预览", "latex": "暂无预览"}


def render_engine_summary(payload: dict) -> dict[str, str]:
    heads = ", ".join(payload.get("unmapped_heads") or [])
    digest = payload.get("content_hash", "")[:12]
    text = f"engine_object {heads} {digest}".strip()
    return {"plain": text[:240], "latex": "暂无预览"}


def _plain(node: dict, symbols: dict) -> str:
    if "int" in node:
        return node["int"]
    if "rational" in node:
        return f"{node['rational'][0]}/{node['rational'][1]}"
    if "approx" in node:
        precision = node["approx"].get("precision")
        accuracy = node["approx"].get("accuracy")
        suffix = []
        if precision is not None:
            suffix.append(f"precision={precision}")
        if accuracy is not None:
            suffix.append(f"accuracy={accuracy}")
        extra = f" [{', '.join(suffix)}]" if suffix else ""
        return f"{node['approx']['value']}{extra}"
    if "const" in node:
        return node["const"]
    if "sym" in node:
        return _name(node["sym"], symbols)
    if "param" in node:
        return node["param"]
    if "branch_param" in node:
        return node["branch_param"]
    if "call" in node:
        args = ", ".join(_plain(arg, symbols) for arg in node["args"])
        return f"{node['call']}({args})"
    if "piecewise" in node:
        return "piecewise(...)"
    if "vector" in node:
        return "[" + ", ".join(_plain(item, symbols) for item in node["vector"]) + "]"
    if "matrix" in node:
        return "matrix"
    return "暂无预览"


def _latex(node: dict, symbols: dict) -> str:
    if "sym" in node:
        return _latex_name(node["sym"], symbols)
    if "int" in node:
        return node["int"]
    if "rational" in node:
        return f"\\frac{{{node['rational'][0]}}}{{{node['rational'][1]}}}"
    if "const" in node:
        return {"pi": r"\pi", "e": "e", "i": "i", "inf": r"\infty", "neg_inf": r"-\infty", "complex_inf": r"\infty", "true": r"\mathrm{true}", "false": r"\mathrm{false}"}.get(node["const"], node["const"])
    if "call" in node and node["call"] in {"add", "mul"} and len(node["args"]) == 2:
        left = _latex(node["args"][0], symbols)
        right = _latex(node["args"][1], symbols)
        joiner = "+" if node["call"] == "add" else r"\cdot "
        return f"{left}{joiner}{right}"
    if "call" in node:
        args = ", ".join(_latex(arg, symbols) for arg in node["args"])
        return f"\\mathrm{{{node['call']}}}({args})"
    return _plain(node, symbols)


def _name(symbol_id: str, symbols: dict) -> str:
    meta = symbols.get(symbol_id) or {}
    return str(meta.get("display_name") or symbol_id)


def _latex_name(symbol_id: str, symbols: dict) -> str:
    return _escape_latex(_name(symbol_id, symbols))


def _escape_latex(value: str) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "$": r"\$",
        "&": r"\&",
        "%": r"\%",
        "#": r"\#",
        "_": r"\_",
        "^": r"\^{}",
    }
    return "".join(replacements.get(char, char) for char in value)


def summarize_wxf_node(node: object) -> str:
    if isinstance(node, WLSymbol):
        return node.full
    if isinstance(node, WLFunction):
        head = symbol_full(node.head) or summarize_wxf_node(node.head)
        return f"{head}[{len(node.args)}]"
    return type(node).__name__

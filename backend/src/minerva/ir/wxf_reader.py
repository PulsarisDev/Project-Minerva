from dataclasses import dataclass

WXF_VERSION = b"8"
WXF_SEPARATOR = b":"
WXF_COMPRESS = b"C"

FUNCTION = b"f"
SYMBOL = b"s"
STRING = b"S"
BINARY = b"B"
INT8 = b"C"
INT16 = b"j"
INT32 = b"i"
INT64 = b"L"
REAL64 = b"r"
BIGINT = b"I"
BIGREAL = b"R"
PACKED = bytes((0xC1,))
NUMERIC = bytes((0xC2,))
ASSOCIATION = b"A"
RULE = b"-"
RULE_DELAYED = b":"

ARRAY_SIZE = {
    0x00: 1,
    0x01: 2,
    0x02: 4,
    0x03: 8,
    0x10: 1,
    0x11: 2,
    0x12: 4,
    0x13: 8,
    0x22: 4,
    0x23: 8,
    0x33: 8,
    0x34: 16,
}
ARRAY_NAME = {
    0x00: "Integer8",
    0x01: "Integer16",
    0x02: "Integer32",
    0x03: "Integer64",
    0x10: "UnsignedInteger8",
    0x11: "UnsignedInteger16",
    0x12: "UnsignedInteger32",
    0x13: "UnsignedInteger64",
    0x22: "Real32",
    0x23: "Real64",
    0x33: "ComplexReal32",
    0x34: "ComplexReal64",
}

BANNED_SYMBOLS = {
    "System`Run",
    "System`RunProcess",
    "System`Import",
    "System`Export",
    "System`Get",
    "System`Needs",
    "System`ToExpression",
    "System`SetDirectory",
    "System`FileNames",
    "System`URLFetch",
    "System`PacletInstall",
    "System`Put",
    "System`Read",
    "System`Write",
    "System`Install",
    "System`Uninstall",
    "System`StartProcess",
    "System`SystemOpen",
    "System`BinaryDeserialize",
}


class WXFError(Exception):
    pass


@dataclass(frozen=True)
class WXFLimits:
    max_bytes: int = 1_048_576
    max_depth: int = 64
    max_nodes: int = 50_000
    max_array_bytes: int = 8 * 1024 * 1024


@dataclass(frozen=True)
class WLInt:
    value: int


@dataclass(frozen=True)
class WLReal:
    value: float


@dataclass(frozen=True)
class WLBigInteger:
    text: str


@dataclass(frozen=True)
class WLBigReal:
    text: str


@dataclass(frozen=True)
class WLString:
    value: str


@dataclass(frozen=True)
class WLBytes:
    value: bytes


@dataclass(frozen=True)
class WLSymbol:
    raw: str
    full: str


@dataclass(frozen=True)
class WLFunction:
    head: object
    args: tuple


@dataclass(frozen=True)
class WLRule:
    lhs: object
    rhs: object
    delayed: bool


@dataclass(frozen=True)
class WLAssociation:
    rules: tuple


@dataclass(frozen=True)
class WLPackedArray:
    type_name: str
    dimensions: tuple
    data: bytes
    numeric: bool = False


def normalize_symbol(raw: str) -> str:
    if "`" not in raw:
        return f"System`{raw}"
    return raw


def symbol_full(node: object) -> str | None:
    if isinstance(node, WLSymbol):
        return node.full
    return None


def read_wxf(data: bytes, limits: WXFLimits | None = None) -> object:
    value, _spans = read_wxf_with_spans(data, limits)
    return value


def read_wxf_with_spans(data: bytes, limits: WXFLimits | None = None) -> tuple[object, dict[int, tuple[int, int]]]:
    limits = limits or WXFLimits()
    if data.startswith(WXF_VERSION + WXF_COMPRESS):
        raise WXFError("compressed wxf rejected")
    if not data.startswith(WXF_VERSION + WXF_SEPARATOR):
        raise WXFError("wxf header must be uncompressed 8:")
    if len(data) > limits.max_bytes:
        raise WXFError("wxf exceeds byte limit")
    reader = _Reader(data, 2, limits)
    value = reader.read_expr()
    if reader.position != len(data):
        raise WXFError("trailing wxf bytes")
    return value, reader.spans


def unwrap_transport(node: object) -> object:
    if not isinstance(node, WLFunction) or symbol_full(node.head) != "System`HoldComplete":
        raise WXFError("transport envelope must be one System`HoldComplete")
    if len(node.args) != 1:
        raise WXFError("transport HoldComplete must have one argument")
    inner = node.args[0]
    if isinstance(inner, WLFunction) and symbol_full(inner.head) == "System`HoldComplete":
        raise WXFError("double transport hold")
    return inner


def assert_reconstructable(node: object) -> None:
    for symbol in _symbols(node):
        if symbol in BANNED_SYMBOLS or not _allowed_reconstruction_symbol(symbol):
            raise WXFError(f"reconstruction rejected symbol: {symbol}")


def _allowed_reconstruction_symbol(symbol: str) -> bool:
    if symbol in BANNED_SYMBOLS:
        return False
    if symbol.startswith("Minerva`"):
        return True
    if symbol.startswith("System`"):
        name = symbol.split("`", 1)[1]
        return name in {
            "HoldComplete",
            "Plus",
            "Times",
            "Power",
            "Sqrt",
            "Rational",
            "List",
            "Rule",
            "RuleDelayed",
            "Association",
            "SeriesData",
            "ConditionalExpression",
            "Piecewise",
            "Pi",
            "E",
            "I",
            "Infinity",
            "DirectedInfinity",
            "ComplexInfinity",
            "True",
            "False",
        }
    return False


class _Reader:
    def __init__(self, data: bytes, position: int, limits: WXFLimits) -> None:
        self.data = data
        self.position = position
        self.limits = limits
        self.nodes = 0
        self.depth = 0
        self.spans: dict[int, tuple[int, int]] = {}

    def read_expr(self) -> object:
        start = self.position
        value = self._read_expr()
        self.spans[id(value)] = (start, self.position)
        return value

    def _read_expr(self) -> object:
        self.depth += 1
        if self.depth > self.limits.max_depth:
            raise WXFError("wxf depth limit")
        self.nodes += 1
        if self.nodes > self.limits.max_nodes:
            raise WXFError("wxf node limit")
        try:
            token = self._byte()
            if token == FUNCTION:
                arity = self._varint()
                head = self.read_expr()
                args = tuple(self.read_expr() for _ in range(arity))
                return WLFunction(head, args)
            if token == SYMBOL:
                return self._symbol()
            if token == STRING:
                return WLString(self._text())
            if token == BINARY:
                return WLBytes(self._block())
            if token == INT8:
                return WLInt(int.from_bytes(self._fixed(1), "little", signed=True))
            if token == INT16:
                return WLInt(int.from_bytes(self._fixed(2), "little", signed=True))
            if token == INT32:
                return WLInt(int.from_bytes(self._fixed(4), "little", signed=True))
            if token == INT64:
                return WLInt(int.from_bytes(self._fixed(8), "little", signed=True))
            if token == REAL64:
                import struct

                return WLReal(struct.unpack("<d", self._fixed(8))[0])
            if token == BIGINT:
                return WLBigInteger(self._text())
            if token == BIGREAL:
                return WLBigReal(self._text())
            if token in {PACKED, NUMERIC}:
                return self._array(numeric=token == NUMERIC)
            if token == ASSOCIATION:
                count = self._varint()
                rules = tuple(self._expect_rule() for _ in range(count))
                return WLAssociation(rules)
            if token in {RULE, RULE_DELAYED}:
                return WLRule(self.read_expr(), self.read_expr(), delayed=token == RULE_DELAYED)
            raise WXFError(f"unexpected wxf token: {token!r}")
        finally:
            self.depth -= 1

    def _expect_rule(self) -> WLRule:
        rule = self.read_expr()
        if not isinstance(rule, WLRule):
            raise WXFError("association entry must keep Rule and RuleDelayed distinct")
        return rule

    def _array(self, *, numeric: bool) -> WLPackedArray:
        type_byte = self._byte()[0]
        if type_byte not in ARRAY_SIZE:
            raise WXFError("unknown array type")
        rank = self._varint()
        if rank <= 0 or rank > 16:
            raise WXFError("invalid array rank")
        dimensions = tuple(self._varint() for _ in range(rank))
        count = 1
        for dimension in dimensions:
            if dimension <= 0:
                raise WXFError("invalid array dimension")
            count *= dimension
            if count > self.limits.max_array_bytes:
                raise WXFError("array memory limit")
        byte_count = count * ARRAY_SIZE[type_byte]
        if byte_count > self.limits.max_array_bytes:
            raise WXFError("array memory limit")
        return WLPackedArray(ARRAY_NAME[type_byte], dimensions, self._fixed(byte_count), numeric)

    def _symbol(self) -> WLSymbol:
        raw = self._text()
        return WLSymbol(raw, normalize_symbol(raw))

    def _text(self) -> str:
        return self._block().decode("utf-8")

    def _block(self) -> bytes:
        return self._fixed(self._varint())

    def _fixed(self, length: int) -> bytes:
        if length < 0 or self.position + length > len(self.data):
            raise WXFError("truncated wxf")
        chunk = self.data[self.position : self.position + length]
        self.position += length
        return chunk

    def _byte(self) -> bytes:
        return self._fixed(1)

    def _varint(self) -> int:
        value = 0
        shift = 0
        for _ in range(9):
            byte = self._byte()[0]
            value |= (byte & 0x7F) << shift
            if byte & 0x80 == 0:
                return value
            shift += 7
        raise WXFError("varint too long")


def _symbols(node: object) -> list[str]:
    found: list[str] = []
    if isinstance(node, WLSymbol):
        found.append(node.full)
    elif isinstance(node, WLFunction):
        found.extend(_symbols(node.head))
        for arg in node.args:
            found.extend(_symbols(arg))
    elif isinstance(node, WLRule):
        found.extend(_symbols(node.lhs))
        found.extend(_symbols(node.rhs))
    elif isinstance(node, WLAssociation):
        for rule in node.rules:
            found.extend(_symbols(rule))
    return found

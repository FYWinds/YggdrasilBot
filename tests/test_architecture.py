"""Which package may import which, read from the source: no import cycle anywhere, function-level imports included."""

import ast
import collections
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1] / "yggdrasil"
_SKIP_PARTS = frozenset({"_proto", "devtools", "__pycache__"})


def _scan_imports() -> tuple[set[str], dict[str, set[str]], dict[str, set[str]]]:
    top: dict[str, set[str]] = collections.defaultdict(set)
    fn: dict[str, set[str]] = collections.defaultdict(set)
    units: set[str] = set()
    for path in sorted(_ROOT.rglob("*.py")):
        if _SKIP_PARTS & set(path.parts):
            continue
        rel = path.relative_to(_ROOT)
        unit = rel.stem if len(rel.parts) == 1 else rel.parts[0]
        units.add(unit)
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))

        class _Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.in_fn = 0
                self.in_tc = 0

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                self.in_fn += 1
                self.generic_visit(node)
                self.in_fn -= 1

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                self.in_fn += 1
                self.generic_visit(node)
                self.in_fn -= 1

            def visit_If(self, node: ast.If) -> None:
                is_tc = (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING") or (
                    isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING"
                )
                if is_tc:
                    self.in_tc += 1
                    for stmt in node.body:
                        self.visit(stmt)
                    self.in_tc -= 1
                    for stmt in node.orelse:
                        self.visit(stmt)
                else:
                    self.generic_visit(node)

            def _record(self, mod: str) -> None:
                if self.in_tc or not mod.startswith("yggdrasil."):
                    return
                target = mod.split(".")[1]
                if target != unit and target not in _SKIP_PARTS:
                    (fn if self.in_fn else top)[unit].add(target)

            def visit_Import(self, node: ast.Import) -> None:
                for alias in node.names:
                    self._record(alias.name)

            def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
                if node.module == "yggdrasil":
                    for alias in node.names:
                        self._record(f"yggdrasil.{alias.name}")
                elif node.module:
                    self._record(node.module)

        _Visitor().visit(tree)
    return units, top, fn


def _sccs(units: set[str], graph: dict[str, set[str]]) -> set[frozenset[str]]:
    idx = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    result: set[frozenset[str]] = set()

    def strongconnect(v: str) -> None:
        nonlocal idx
        index[v] = low[v] = idx
        idx += 1
        stack.append(v)
        on_stack.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                strongconnect(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                result.add(frozenset(comp))

    for u in sorted(units):
        if u not in index:
            strongconnect(u)
    return result


def test_the_packages_form_layers() -> None:
    units, top, fn = _scan_imports()
    edges = {u: top[u] | fn[u] for u in units}

    assert _sccs(units, edges) == set(), "import cycles"
    # What the absence of cycles does not imply:
    assert edges["schema"] == set()  # pure contracts
    assert edges["audit"] <= {"core", "db", "runtime"}
    assert {u for u in units if "bot" in edges[u]} <= {"__main__"}  # the NoneBot plugin package
    assert {u for u in units if "admin" in edges[u]} <= {"__main__", "ops"}  # an HTTP layer, not a service layer
    assert {u for u in ("admin", "stickers", "stores") if "agent" in edges[u]} == set()
    assert edges["stores"].isdisjoint({"backfill", "moderation", "sandbox"})

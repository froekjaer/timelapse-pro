"""Edge code must run on Python 3.10 (Ubuntu 22.04, Edge2).

2026-12-26: `from datetime import UTC` (3.11+) in edge/headend_maintenance.py
crash-looped the Edge agent on Edge2 and rolled back signed release
v2.9.1-lab.6 with post_restart_health_timeout.  Edge1 (Ubuntu 24.04, 3.12)
never showed it.  This guard rejects stdlib names that 3.10 lacks, without
needing a 3.10 interpreter in CI.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EDGE = ROOT / "edge"

# stdlib names added in Python 3.11+ that Edge code is likely to reach for.
NEWER_THAN_310 = {
    "datetime": {"UTC"},
    "typing": {"Self", "LiteralString", "Never", "assert_never", "assert_type",
               "reveal_type", "TypeVarTuple", "Unpack", "Required", "NotRequired",
               "dataclass_transform", "override", "TypeAliasType", "get_overloads"},
    "enum": {"StrEnum", "verify", "member", "nonmember", "ReprEnum", "EnumCheck"},
    "asyncio": {"TaskGroup", "timeout", "timeout_at", "Runner"},
    "hashlib": {"file_digest"},
    "itertools": {"batched"},
    "contextlib": {"chdir"},
}
NEW_MODULES = {"tomllib", "wsgiref.types"}
NEW_ATTRS = {("datetime", "UTC")}


def _edge_files():
    return [p for p in EDGE.rglob("*.py") if "__pycache__" not in p.parts and "tests" not in p.parts]


def test_edge_code_avoids_python_311_plus_stdlib_names():
    problems = []
    for path in _edge_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                bad = NEWER_THAN_310.get(node.module, set())
                for alias in node.names:
                    if alias.name in bad:
                        problems.append(f"{path.relative_to(ROOT)}:{node.lineno} from {node.module} import {alias.name}")
                if node.module in NEW_MODULES:
                    problems.append(f"{path.relative_to(ROOT)}:{node.lineno} from {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in NEW_MODULES:
                        problems.append(f"{path.relative_to(ROOT)}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if (node.value.id, node.attr) in NEW_ATTRS:
                    problems.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.value.id}.{node.attr}")
            elif isinstance(node, ast.TryStar if hasattr(ast, "TryStar") else ()):
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno} except*")
    assert problems == [], "Python 3.10 (Edge2) incompatible:\n" + "\n".join(problems)


def test_headend_maintenance_uses_timezone_utc():
    from importlib import util
    spec = util.spec_from_file_location("headend_maintenance", EDGE / "headend_maintenance.py")
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from datetime import timezone
    assert mod.UTC is timezone.utc

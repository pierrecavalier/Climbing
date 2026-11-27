import ast
import importlib
from pathlib import Path

import climbing

PACKAGE = Path(climbing.__file__).parent

#: Each subpackage may only import the ones listed (dependencies go one way).
ALLOWED = {
    "arkose": {"arkose"},
    "database": {"arkose", "database"},
    "analysis": {"arkose", "database", "analysis"},
}


def modules():
    for path in sorted(PACKAGE.rglob("*.py")):
        parts = path.relative_to(PACKAGE).with_suffix("").parts
        yield path, ".".join(("climbing", *parts)).removesuffix(".__init__")


def test_every_module_imports():
    for _, name in modules():
        importlib.import_module(name)


def test_dependencies_go_one_way():
    for path, name in modules():
        parts = name.split(".")
        if len(parts) < 2 or parts[1] not in ALLOWED:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                target = node.module.split(".")
                if target[0] == "climbing" and len(target) > 1:
                    assert target[1] in ALLOWED[parts[1]], (
                        f"{name} imports {node.module}"
                    )

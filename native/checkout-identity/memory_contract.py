"""Build-only Unicode vocabulary for memory and shared lowercase context.

Owner: memory term contract. Allowed: stdlib. Forbidden: runtime policy/store
imports. Caller: pretool_contract.py. Verification: source/native term corpus.
"""
import ast
import json
from pathlib import Path
import unicodedata


def emit(output):
    evaluator = Path(__file__).resolve().parents[2] / "scripts/agent_experience_eval.py"
    evaluator_tree = ast.parse(evaluator.read_text(encoding="utf-8"))
    description = " ".join((ast.get_docstring(evaluator_tree) or "").split())
    if not description.isascii() or "%" in description:
        description = ""
    print("cargo:rustc-env=MORU_EXPERIENCE_DESCRIPTION=" + description)
    engine = Path(__file__).resolve().parents[2] / "scripts/agent_project_memory.py"
    tree = ast.parse(engine.read_text(encoding="utf-8"))
    for name in ("MAX_RECALL_ITEMS", "MAX_RECALL_CHARS", "MAX_PREVIOUS_CHARS"):
        stores = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
                  and node.id == name and isinstance(node.ctx, ast.Store)]
        literal = next((node.value for node in tree.body if isinstance(node, ast.Assign)
                        and len(node.targets) == 1 and len(stores) == 1 and node.targets[0] is stores[0]), None)
        value = literal.value if isinstance(literal, ast.Constant) and type(literal.value) is int else ""
        print(f"cargo:rustc-env=MORU_EXPERIENCE_{name}={value}")

    ranges, folds, lower, cased, ignored, spaces, start = [], [], [], [], [], [], None
    for point in range(0x110000):
        char = chr(point)
        enabled = char.isalnum() or char == "_"
        if enabled and start is None:
            start = point
        elif not enabled and start is not None:
            ranges.append((start, point - 1))
            start = None
        if char.casefold() != char:
            folds.append((point, char.casefold()))
        if char.lower() != char:
            lower.append((point, char.lower()))
        # Derive effective casing/ignorable context from the builder's lower
        # oracle, including characters with both Unicode properties.
        if (char + "Σ").lower().endswith("ς"):
            cased.append(point)
        elif ("A" + char + "Σ").lower().endswith("ς"):
            ignored.append(point)
        if char.isspace():
            spaces.append(point)
    if start is not None:
        ranges.append((start, 0x10ffff))
    rows = [f'const MEMORY_UNICODE: &str = "{unicodedata.unidata_version}";',
            f'const MEMORY_LEADING_DOT_SUFFIX: bool = {str(Path("..x").stem != "..x").lower()};',
            'const WORD_RANGES: &[(u32,u32)] = &[']
    rows.extend(f'({low},{high}),' for low, high in ranges)
    rows.extend(['];', 'const CASE_FOLDS: &[(u32,&str)] = &['])
    rows.extend(f'({point},{json.dumps(fold, ensure_ascii=False)}),' for point, fold in folds)
    rows.append('];')
    rows.append('const LOWER_MAP: &[(u32,&str)] = &[')
    rows.extend(f'({point},{json.dumps(value, ensure_ascii=False)}),' for point, value in lower)
    rows.append('];')
    rows.append('const PYTHON_SPACE: &[u32] = &[')
    rows.extend(f'{point},' for point in spaces)
    rows.append('];')
    output.write_text("\n".join(rows) + "\n", encoding="utf-8")
    rows = []
    for name, points in (("LOWER_CASED", cased), ("LOWER_IGNORED", ignored)):
        rows.append(f'const {name}: &[u32] = &[')
        rows.extend(f'{point},' for point in points)
        rows.append('];')
    output.with_name("lower_context.rs").write_text("\n".join(rows) + "\n", encoding="utf-8")

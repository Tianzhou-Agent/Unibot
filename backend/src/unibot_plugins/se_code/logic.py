"""Deterministic code analyses: McCabe complexity, nesting, Halstead volume and the Maintainability Index from the
Python AST, import layering against the architecture, secret scanning with strict redaction, technical debt markers,
and the quality gate. Nothing here keeps source text: callers get metrics and redacted findings only."""

from __future__ import annotations

import ast
import hashlib
import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from unibot_plugins.se_code.models import (
    METRIC_CATEGORIES,
    Artifact,
    CodeDoc,
    Finding,
    FunctionMetrics,
    ModuleMetrics,
    StatusChange,
    Thresholds,
)
from unibot_plugins.sekit import SeError, artifact_id, utc_now
from unibot_plugins.sekit.contracts import ComponentView, GateSignal, LayerRulesView

# Fixed review rules beside the configurable thresholds.
MAX_PARAMETERS = 6
MAX_FUNCTION_LINES = 80


def source_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def line_counts(text: str) -> tuple[int, int]:
    """(total lines, lines of code: neither blank nor a comment-only line)."""
    lines = text.splitlines()
    code = [line for line in lines if line.strip() and not line.strip().startswith("#")]
    return len(lines), len(code)


def parse_python(text: str) -> ast.Module:
    try:
        return ast.parse(text)
    except SyntaxError as exc:
        raise SeError(f"The source is not valid Python (line {exc.lineno}: {exc.msg})") from exc


# --- Complexity, nesting, Halstead, Maintainability Index --------------------------------------------------------

_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_DECISIONS = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.Assert)
_BLOCKS: tuple[type[ast.AST], ...] = (
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.Match,
    *((ast.TryStar,) if hasattr(ast, "TryStar") else ()),
)
_KEYWORDS: dict[type[ast.AST], str] = {
    ast.Return: "return",
    ast.If: "if",
    ast.IfExp: "if-else",
    ast.For: "for",
    ast.AsyncFor: "for",
    ast.While: "while",
    ast.Raise: "raise",
    ast.Try: "try",
    ast.ExceptHandler: "except",
    ast.With: "with",
    ast.AsyncWith: "with",
    ast.Assert: "assert",
    ast.Await: "await",
    ast.Yield: "yield",
    ast.YieldFrom: "yield",
    ast.Lambda: "lambda",
    ast.Delete: "del",
    ast.Break: "break",
    ast.Continue: "continue",
    ast.Match: "match",
    ast.match_case: "case",
}


def own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """The descendants of ``node`` outside nested functions and classes (lambdas included)."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, _SCOPES):
            continue
        yield child
        stack.extend(ast.iter_child_nodes(child))


def _irrefutable(case: ast.match_case) -> bool:
    return isinstance(case.pattern, ast.MatchAs) and case.pattern.pattern is None and case.guard is None


def cyclomatic(node: ast.AST) -> int:
    """McCabe complexity: 1 + if/elif + conditional expression + for/while + except + assert + each comprehension
    for and if + each extra boolean operand + each match case except a final catch-all."""
    total = 1
    for child in own_nodes(node):
        if isinstance(child, _DECISIONS):
            total += 1
        elif isinstance(child, ast.BoolOp):
            total += len(child.values) - 1
        elif isinstance(child, ast.comprehension):
            total += 1 + len(child.ifs)
        elif isinstance(child, ast.match_case) and not _irrefutable(child):
            total += 1
    return total


def _block_depth(statements: Sequence[ast.stmt], level: int) -> int:
    return max([level, *(_statement_depth(statement, level) for statement in statements)])


def _statement_depth(statement: ast.stmt, level: int) -> int:
    if isinstance(statement, _SCOPES):
        return level
    if isinstance(statement, ast.If):
        depth = _block_depth(statement.body, level + 1)
        orelse = statement.orelse
        if len(orelse) == 1 and isinstance(orelse[0], ast.If):  # elif stays on the same level
            return max(depth, _statement_depth(orelse[0], level))
        return max(depth, _block_depth(orelse, level + 1))
    if isinstance(statement, _BLOCKS):
        inner = level + 1
        blocks: list[Sequence[ast.stmt]] = [getattr(statement, name, []) for name in ("body", "orelse", "finalbody")]
        blocks += [handler.body for handler in getattr(statement, "handlers", [])]
        blocks += [case.body for case in getattr(statement, "cases", [])]
        return max([inner, *(_block_depth(block, inner) for block in blocks)])
    return level


def max_nesting(function: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """The deepest nesting of control blocks (if, loops, with, try, match) in a function body; elif adds none."""
    return _block_depth(function.body, 0)


def halstead(node: ast.AST, *, nested: bool = False) -> dict[str, float]:
    """Halstead counts and volume V = N log2 n. Operators: arithmetic, boolean, comparison and augmented
    operators, assignment, call, subscript, attribute access and statement keywords; operands: names, constants,
    parameters and attribute names. ``nested`` includes nested functions and classes (a whole module)."""
    operators: list[str] = []
    operands: list[str] = []
    for child in ast.walk(node) if nested else own_nodes(node):
        if isinstance(child, (ast.BinOp, ast.UnaryOp)):
            operators.append(type(child.op).__name__)
        elif isinstance(child, ast.BoolOp):
            operators += [type(child.op).__name__] * (len(child.values) - 1)
        elif isinstance(child, ast.Compare):
            operators += [type(op).__name__ for op in child.ops]
        elif isinstance(child, ast.AugAssign):
            operators.append(type(child.op).__name__ + "=")
        elif isinstance(child, ast.Assign):
            operators += ["="] * len(child.targets)
        elif isinstance(child, ast.AnnAssign) and child.value is not None:
            operators.append("=")
        elif isinstance(child, ast.NamedExpr):
            operators.append(":=")
        elif isinstance(child, ast.Call):
            operators.append("()")
        elif isinstance(child, ast.Subscript):
            operators.append("[]")
        elif isinstance(child, ast.Attribute):
            operators.append(".")
            operands.append(child.attr)
        elif isinstance(child, ast.comprehension):
            operators += ["for"] + ["if"] * len(child.ifs)
        elif isinstance(child, ast.Name):
            operands.append(child.id)
        elif isinstance(child, ast.Constant):
            operands.append(repr(child.value))
        elif isinstance(child, ast.arg):
            operands.append(child.arg)
        keyword = _KEYWORDS.get(type(child))
        if keyword is not None:
            operators.append(keyword)
    distinct = len(set(operators)) + len(set(operands))
    length = len(operators) + len(operands)
    volume = length * math.log2(distinct) if distinct > 1 else 0.0
    return {
        "distinct_operators": len(set(operators)),
        "distinct_operands": len(set(operands)),
        "total_operators": len(operators),
        "total_operands": len(operands),
        "volume": volume,
    }


def maintainability_index(volume: float, complexity: int, lines: int) -> float:
    """The normalized Maintainability Index (0-100):
    max(0, (171 - 5.2 ln V - 0.23 CC - 16.2 ln LOC) * 100 / 171), with V and LOC at least 1."""
    raw = 171 - 5.2 * math.log(max(volume, 1.0)) - 0.23 * complexity - 16.2 * math.log(max(lines, 1))
    return round(max(0.0, raw * 100 / 171), 2)


def _parameters(function: ast.FunctionDef | ast.AsyncFunctionDef, in_class: bool) -> int:
    args = function.args
    positional = [*args.posonlyargs, *args.args]
    count = len(positional) + len(args.kwonlyargs) + (args.vararg is not None) + (args.kwarg is not None)
    if in_class and positional and positional[0].arg in ("self", "cls"):
        count -= 1
    return count


def _functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, bool]]:
    """(qualified name, node, defined directly in a class) of every function, in source order."""
    stack: list[tuple[str, ast.AST]] = [("", tree)]
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, bool]] = []
    while stack:
        prefix, node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                found.append((name, child, isinstance(node, ast.ClassDef)))
                stack.append((f"{name}.", child))
            elif isinstance(child, ast.ClassDef):
                stack.append((f"{prefix}{child.name}.", child))
            elif isinstance(child, ast.stmt):
                stack.append((prefix, child))
    return sorted(found, key=lambda item: (item[1].lineno, item[0]))


def analyze_python(text: str) -> tuple[list[FunctionMetrics], ModuleMetrics]:
    tree = parse_python(text)
    functions = []
    for name, node, in_class in _functions(tree):
        complexity = cyclomatic(node)
        lines = (node.end_lineno or node.lineno) - node.lineno + 1
        volume = halstead(node)["volume"]
        functions.append(
            FunctionMetrics(
                name=name,
                line=node.lineno,
                complexity=complexity,
                max_nesting=max_nesting(node),
                parameters=_parameters(node, in_class),
                lines=lines,
                halstead_volume=round(volume, 2),
                maintainability_index=maintainability_index(volume, complexity, lines),
            )
        )
    module_volume = halstead(tree, nested=True)["volume"]
    total = max(1, sum(item.complexity for item in functions) + cyclomatic(tree) - 1)
    _, code_lines = line_counts(text)
    module = ModuleMetrics(
        functions=len(functions),
        max_complexity=max((item.complexity for item in functions), default=0),
        mean_complexity=round(sum(item.complexity for item in functions) / len(functions), 2) if functions else 0.0,
        total_complexity=total,
        max_nesting=max((item.max_nesting for item in functions), default=0),
        halstead_volume=round(module_volume, 2),
        maintainability_index=maintainability_index(module_volume, total, code_lines),
    )
    return functions, module


def metric_findings(artifact: Artifact, thresholds: Thresholds) -> list[dict[str, Any]]:
    """Threshold breaches of an analyzed artifact's stored metrics (recomputed when the thresholds change)."""
    found = []
    path = artifact.path

    def add(rule: str, category: str, severity: str, line: int | None, key: str, message: str) -> None:
        found.append({"rule_id": rule, "category": category, "severity": severity, "line": line,
                      "fingerprint": f"{rule}:{path}:{key}", "message": message})  # fmt: skip

    for item in artifact.functions:
        if item.complexity > thresholds.max_complexity:
            add("CPLX-001", "complexity", "high", item.line, item.name,
                f"{item.name} has cyclomatic complexity {item.complexity} (max {thresholds.max_complexity})")  # fmt: skip
        if item.max_nesting > thresholds.max_nesting:
            add("NEST-001", "nesting", "medium", item.line, item.name,
                f"{item.name} nests control blocks {item.max_nesting} deep (max {thresholds.max_nesting})")  # fmt: skip
        if item.parameters > MAX_PARAMETERS:
            add("PARAM-001", "parameters", "low", item.line, item.name,
                f"{item.name} takes {item.parameters} parameters (max {MAX_PARAMETERS})")  # fmt: skip
        if item.lines > MAX_FUNCTION_LINES:
            add("FLEN-001", "function_length", "low", item.line, item.name,
                f"{item.name} is {item.lines} lines long (max {MAX_FUNCTION_LINES})")  # fmt: skip
    module = artifact.module_metrics
    if module is not None and module.maintainability_index < thresholds.min_maintainability:
        add("MI-001", "maintainability", "high", None, "module",
            f"Maintainability Index {module.maintainability_index} is below {thresholds.min_maintainability}")  # fmt: skip
    return found


# --- Import layering ----------------------------------------------------------------------------------------------


def module_name(path: str) -> str:
    """'src/orders/api.py' -> 'orders.api'; a package's __init__.py names the package."""
    stem = re.sub(r"\.pyi?$", "", path.strip("/"))
    stem = re.sub(r"^(src|lib)/", "", stem)
    parts = [part for part in stem.split("/") if part]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def import_edges(text: str, module: str, *, is_package: bool) -> list[tuple[int, str]]:
    """(line, imported module) of every import; relative imports resolved against ``module``; a name imported
    from a module is given as ``module.name`` so it resolves to a submodule when one is mapped."""
    edges: list[tuple[int, str]] = []
    for node in ast.walk(parse_python(text)):
        if isinstance(node, ast.Import):
            edges += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                package = module.split(".") if is_package else module.split(".")[:-1]
                anchor = package[: len(package) - (node.level - 1)] if node.level > 1 else package
                base = ".".join([*anchor, *([base] if base else [])])
            for alias in node.names:
                edges.append((node.lineno, base if alias.name == "*" else f"{base}.{alias.name}".strip(".")))
    return sorted(set(edges))


def resolve_component(module: str, mapping: dict[str, str]) -> str | None:
    """The component of the longest mapped module prefix of ``module``."""
    best = max(
        (prefix for prefix in mapping if module == prefix or module.startswith(prefix + ".")), key=len, default=None
    )
    return mapping[best] if best is not None else None


def layer_rule(rules: LayerRulesView, source_layer: str, target_layer: str) -> str | None:
    """The layer rule a dependency source_layer -> target_layer breaks, or None (both layers must be known)."""
    position = {layer: index for index, layer in enumerate(rules.layers)}
    if (source_layer, target_layer) in {(item.source_layer, item.target_layer) for item in rules.allowed_transitions}:
        return None
    upper, lower = position[source_layer], position[target_layer]
    if upper == lower:
        return None if rules.allow_same_layer else "same_layer"
    if lower < upper:
        return "upward_dependency"
    if rules.mode == "strict" and lower > upper + 1:
        return "skips_layer"
    return None


def check_imports(
    edges: Sequence[tuple[str, int, str, str]],
    mapping: dict[str, str],
    components: dict[str, ComponentView],
    rules: LayerRulesView,
    declared: set[tuple[str, str]],
) -> dict[str, Any]:
    """Check (path, line, source component, imported module) edges against the layer rules and the declared
    architecture dependencies."""
    violations: list[dict[str, Any]] = []
    undeclared: list[dict[str, Any]] = []
    external = 0
    unlayered: set[str] = set()
    checked = 0
    for path, line, source, imported in edges:
        target = resolve_component(imported, mapping)
        if target is None:
            external += 1
            continue
        if target == source:
            continue
        checked += 1
        source_view, target_view = components.get(source), components.get(target)
        source_layer = source_view.layer if source_view else ""
        target_layer = target_view.layer if target_view else ""
        row = {"path": path, "line": line, "imported": imported, "source_component": source,
               "target_component": target, "source_layer": source_layer, "target_layer": target_layer}  # fmt: skip
        if (source, target) not in declared:
            undeclared.append(row)
        if source_layer not in rules.layers or target_layer not in rules.layers:
            unlayered |= {item for item, layer in ((source, source_layer), (target, target_layer))
                          if layer not in rules.layers}  # fmt: skip
            continue
        rule = layer_rule(rules, source_layer, target_layer)
        if rule is not None:
            violations.append({**row, "rule": rule})
    return {
        "checked_edges": checked,
        "external_imports": external,
        "violations": violations,
        "undeclared": undeclared,
        "unlayered_components": sorted(unlayered),
    }


# --- Secrets ------------------------------------------------------------------------------------------------------

MASK = "****"


@dataclass(frozen=True)
class SecretRule:
    id: str
    title: str
    pattern: re.Pattern[str]
    group: int
    # How many leading characters of the match are a public prefix kept in the redaction (e.g. AKIA).
    keep: int = 0


SECRET_RULES: tuple[SecretRule, ...] = (
    SecretRule("SECRET-001", "AWS access key id", re.compile(r"\b((?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16})\b"), 1, 4),
    SecretRule(
        "SECRET-002",
        "AWS secret access key",
        re.compile(r"(?i)aws_?secret_?access_?key\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{40})(?![A-Za-z0-9/+=])"),
        1,
    ),
    SecretRule("SECRET-003", "GitHub token", re.compile(r"\b((?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,255})\b"), 1, 4),
    SecretRule("SECRET-004", "GitHub fine-grained token", re.compile(r"\b(github_pat_[A-Za-z0-9_]{22,255})\b"), 1, 11),
    SecretRule("SECRET-005", "GitLab token", re.compile(r"\b(glpat-[A-Za-z0-9_-]{20,})"), 1, 6),
    SecretRule("SECRET-006", "Slack token", re.compile(r"\b(xox[abposr]-[A-Za-z0-9-]{10,})"), 1, 5),
    SecretRule(
        "SECRET-007",
        "Database URL with embedded credentials",
        re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@'\"]+:([^\s@'\"/]+)@[^\s'\"]+"),
        1,
    ),
    SecretRule(
        "SECRET-008",
        "Hard-coded credential assignment",
        re.compile(
            r"(?i)\b[A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|api_?key|token|access_?key|private_?key)"
            r"[A-Za-z0-9_.-]*['\"]?\s*[:=]\s*(['\"])([^'\"\s]{8,})\1"
        ),
        2,
    ),
    SecretRule("SECRET-010", "High-entropy string literal", re.compile(r"(['\"])([A-Za-z0-9+/=_-]{24,})\1"), 2),
)
PRIVATE_KEY_RULE = ("SECRET-009", "Private key block")
_PRIVATE_KEY_BEGIN = re.compile(r"-----BEGIN ((?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----")
_PRIVATE_KEY_END = re.compile(r"-----END ((?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----")
_PLACEHOLDER = re.compile(
    r"(?i)(example|dummy|placeholder|changeme|change_me|your_|xxxx|\*\*\*\*|\$\{|\{\{|<|redacted|sample)"
)
ENTROPY_THRESHOLD = 4.0


def shannon_entropy(value: str) -> float:
    counts: dict[str, int] = {}
    for character in value:
        counts[character] = counts.get(character, 0) + 1
    return -sum(count / len(value) * math.log2(count / len(value)) for count in counts.values()) if value else 0.0


def _accept(rule: SecretRule, value: str) -> bool:
    if rule.id in ("SECRET-008", "SECRET-010") and (_PLACEHOLDER.search(value) or len(set(value)) <= 2):
        return False
    if rule.id == "SECRET-010":
        mixed = any(c.isdigit() for c in value) and any(c.isupper() for c in value) and any(c.islower() for c in value)
        return mixed and shannon_entropy(value) >= ENTROPY_THRESHOLD
    return True


def mask(value: str, keep: int) -> str:
    """A secret's redaction: its public prefix (at most ``keep`` characters) and a fixed mask, never its length."""
    return value[:keep] + MASK if keep else MASK


def _line_secrets(line: str) -> list[tuple[SecretRule, int, int]]:
    """(rule, start, end) of the secret spans in one line, the most specific rule winning an overlap."""
    taken: list[tuple[SecretRule, int, int]] = []
    for rule in SECRET_RULES:
        for match in rule.pattern.finditer(line):
            start, end = match.span(rule.group)
            if not _accept(rule, match.group(rule.group)):
                continue
            if any(start < other_end and other_start < end for _, other_start, other_end in taken):
                continue
            taken.append((rule, start, end))
    return sorted(taken, key=lambda item: item[1])


def _redact_line(line: str, spans: list[tuple[SecretRule, int, int]]) -> str:
    for rule, start, end in sorted(spans, key=lambda item: -item[1]):
        line = line[:start] + mask(line[start:end], rule.keep) + line[end:]
    return line


def scrub(text: str) -> str:
    """``text`` with every secret the rules recognize redacted, and private key blocks reduced to their header."""
    out: list[str] = []
    in_key = False
    for line in text.split("\n"):
        if in_key:
            if _PRIVATE_KEY_END.search(line):
                in_key = False
            continue
        begin = _PRIVATE_KEY_BEGIN.search(line)
        if begin:
            out.append(line[: begin.end()] + " " + MASK)
            in_key = not _PRIVATE_KEY_END.search(line[begin.end() :])
            continue
        out.append(_redact_line(line, _line_secrets(line)))
    return "\n".join(out)


def scan_secrets(text: str) -> list[dict[str, Any]]:
    """Redacted secret findings: rule, line, column, the redacted value and the redacted line excerpt."""
    findings: list[dict[str, Any]] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        begin = _PRIVATE_KEY_BEGIN.search(line)
        if begin:
            rule_id, title = PRIVATE_KEY_RULE
            findings.append({"rule_id": rule_id, "title": title, "line": index + 1, "column": begin.start() + 1,
                             "redacted": f"-----BEGIN {begin.group(1)}----- {MASK}",
                             "excerpt": (line[: begin.end()] + " " + MASK).strip()[:160]})  # fmt: skip
            while index < len(lines) and not _PRIVATE_KEY_END.search(lines[index]):
                index += 1
            index += 1
            continue
        spans = _line_secrets(line)
        excerpt = _redact_line(line, spans).strip()[:160]
        for rule, start, end in spans:
            row = {"rule_id": rule.id, "title": rule.title, "line": index + 1, "column": start + 1,
                   "redacted": mask(line[start:end], rule.keep), "excerpt": excerpt}  # fmt: skip
            if rule.id == "SECRET-010":
                row["entropy"] = round(shannon_entropy(line[start:end]), 3)
            findings.append(row)
        index += 1
    return findings


# --- Technical debt -----------------------------------------------------------------------------------------------

_MARKER = re.compile(r"(?:#|//|/\*|\*)\s*(TODO|FIXME|HACK|XXX)\b[:\s-]*(.*)")
_MARKER_SEVERITY = {"TODO": "info", "FIXME": "low", "XXX": "medium", "HACK": "medium"}
_NOQA = re.compile(r"#\s*noqa\b")
_TYPE_IGNORE = re.compile(r"#\s*type:\s*ignore\b")
_BARE_EXCEPT = re.compile(r"^\s*except\s*:")


def scan_tech_debt(text: str, *, max_line_length: int, max_file_lines: int, python: bool) -> list[dict[str, Any]]:
    """Debt markers, lint suppressions, bare or broad except clauses, long lines and long files."""
    found: list[dict[str, Any]] = []

    def add(rule: str, category: str, severity: str, line: int | None, key: str, message: str) -> None:
        found.append({"rule_id": rule, "category": category, "severity": severity, "line": line, "key": key,
                      "message": message})  # fmt: skip

    lines = text.splitlines()
    for number, line in enumerate(lines, start=1):
        marker = _MARKER.search(line)
        if marker:
            note = scrub(marker.group(2).strip())[:120]
            add(f"DEBT-{marker.group(1)}", "tech_debt", _MARKER_SEVERITY[marker.group(1)], number, str(number),
                f"{marker.group(1)} marker" + (f": {note}" if note else ""))  # fmt: skip
        if _NOQA.search(line):
            add("DEBT-NOQA", "suppression", "low", number, str(number), "Lint warning suppressed with noqa")
        if _TYPE_IGNORE.search(line):
            add("DEBT-TYPEIGNORE", "suppression", "low", number, str(number), "Type check suppressed with type: ignore")
    tree = None
    if python:
        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            if node.type is None:
                add("EXC-001", "exception_handling", "medium", node.lineno, str(node.lineno),
                    "Bare except also catches SystemExit and KeyboardInterrupt")  # fmt: skip
            elif isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException"):
                if not any(isinstance(child, ast.Raise) for child in ast.walk(node)):
                    add("EXC-002", "exception_handling", "low", node.lineno, str(node.lineno),
                        f"Broad except {node.type.id} swallows errors without re-raising")  # fmt: skip
    elif python:
        for number, line in enumerate(lines, start=1):
            if _BARE_EXCEPT.match(line):
                add("EXC-001", "exception_handling", "medium", number, str(number),
                    "Bare except also catches SystemExit and KeyboardInterrupt")  # fmt: skip
    long_lines = [number for number, line in enumerate(lines, start=1) if len(line) > max_line_length]
    if long_lines:
        add("STYLE-001", "style", "info", long_lines[0], "file",
            f"{len(long_lines)} line(s) exceed {max_line_length} characters (first at line {long_lines[0]})")  # fmt: skip
    if len(lines) > max_file_lines:
        add("STYLE-002", "style", "low", None, "file", f"File has {len(lines)} lines (max {max_file_lines})")
    return sorted(found, key=lambda item: (item["line"] is None, item["line"] or 0, item["rule_id"]))


# --- Findings -----------------------------------------------------------------------------------------------------


def sync_findings(
    doc: CodeDoc, artifact: Artifact, analysis: str, candidates: list[dict[str, Any]]
) -> dict[str, list[str]]:
    """Make the artifact's findings of one analysis match its latest result: new ones are created, a fixed one
    found again is reopened, open ones no longer found are marked fixed; wont_fix and false_positive stay."""
    existing = {item.fingerprint: item for item in doc.findings
                if item.analysis == analysis and item.artifact_id == artifact.id}  # fmt: skip
    changes: dict[str, list[str]] = {"created": [], "reopened": [], "auto_fixed": [], "unchanged": []}
    seen = set()
    for candidate in candidates:
        fingerprint = candidate["fingerprint"]
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        message = scrub(candidate["message"])[:2000]
        finding = existing.get(fingerprint)
        if finding is None:
            finding = Finding.model_validate(
                {
                    "id": artifact_id("FND", doc.next_finding),
                    "artifact_id": artifact.id,
                    "path": artifact.path,
                    "line": candidate["line"],
                    "category": candidate["category"],
                    "rule_id": candidate["rule_id"],
                    "severity": candidate["severity"],
                    "message": message,
                    "analysis": analysis,
                    "fingerprint": fingerprint,
                }
            )
            doc.next_finding += 1
            doc.findings.append(finding)
            changes["created"].append(finding.id)
            continue
        updated = (finding.line, finding.severity, finding.message) != (
            candidate["line"],
            candidate["severity"],
            message,
        )
        finding.line, finding.severity, finding.message = candidate["line"], candidate["severity"], message
        finding.path = artifact.path
        if finding.status == "fixed":
            finding.history.append(StatusChange(from_status="fixed", to_status="open",
                                                note=f"Found again by {analysis} on {artifact.source_digest}"))  # fmt: skip
            finding.status = "open"
            changes["reopened"].append(finding.id)
            updated = True
        else:
            changes["unchanged"].append(finding.id)
        if updated:
            finding.touch()
    for fingerprint, finding in existing.items():
        if fingerprint not in seen and finding.status == "open":
            finding.history.append(StatusChange(from_status="open", to_status="fixed",
                                                note=f"Not found by {analysis} on {artifact.source_digest}"))  # fmt: skip
            finding.status = "fixed"
            finding.touch()
            changes["auto_fixed"].append(finding.id)
    return changes


def quality_card(doc: CodeDoc) -> dict[str, Any]:
    thresholds = doc.thresholds
    open_findings = sorted((item for item in doc.findings if item.status == "open"), key=lambda item: item.id)
    blockers: list[str] = []
    counted: set[str] = set()
    for item in open_findings:
        where = f"{item.path}:{item.line}" if item.line else item.path
        label = f"{item.id} {item.rule_id} at {where}: {item.message}"
        if item.category == "secret":
            counted.add(item.id)
            if thresholds.fail_on_secrets:
                blockers.append(f"{label} (hard-coded secret)")
        elif item.category == "layer_violation":
            counted.add(item.id)
            if thresholds.fail_on_layer_violations:
                blockers.append(f"{label} (layer violation)")
        elif item.severity == "critical":
            counted.add(item.id)
            blockers.append(f"{label} (critical)")
        elif item.category in METRIC_CATEGORIES:
            counted.add(item.id)
            blockers.append(f"{label} (threshold breach)")
    high = [item.id for item in open_findings if item.severity == "high" and item.id not in counted]
    if len(high) > thresholds.max_high_findings:
        blockers.append(
            f"{len(high)} open high finding(s) exceed the maximum of {thresholds.max_high_findings}: {', '.join(high)}"
        )
    analyzed = [item for item in doc.artifacts if item.analyses]
    unanalyzed = [item.id for item in doc.artifacts if not item.analyses]
    if not analyzed:
        verdict, summary = "incomplete", "No artifact is analyzed yet: run analyze_python_complexity or a scan"
    elif blockers:
        verdict, summary = (
            "fail",
            f"{len(blockers)} blocker(s): secrets, layer violations, critical findings or threshold breaches",
        )
    elif unanalyzed:
        verdict, summary = "incomplete", f"Registered but not analyzed: {', '.join(unanalyzed)}"
    else:
        verdict, summary = "pass", f"{len(analyzed)} artifact(s) analyzed: no blocking finding"
    counts: dict[str, dict[str, int]] = {"by_severity": {}, "by_status": {}, "by_category": {}}
    for item in doc.findings:
        for key, value in (("by_severity", item.severity), ("by_status", item.status), ("by_category", item.category)):
            counts[key][value] = counts[key].get(value, 0) + 1
    return {
        "verdict": verdict,
        "summary": summary,
        "blockers": blockers,
        "thresholds": thresholds.model_dump(),
        "artifacts": len(doc.artifacts),
        "analyzed_artifacts": len(analyzed),
        "unanalyzed_artifacts": unanalyzed,
        "open_findings": len(open_findings),
        **{key: dict(sorted(value.items())) for key, value in counts.items()},
    }


def gate_signal(card: dict[str, Any]) -> GateSignal:
    return GateSignal(
        verdict=card["verdict"], summary=card["summary"], blockers=card["blockers"], computed_at=utc_now()
    )

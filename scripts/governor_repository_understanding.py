#!/usr/bin/env python3
"""Evidence-based structural understanding of a local repository.

This module reports only facts recoverable from the checked-out tree. It does
not claim semantic correctness, runtime behavior, or test coverage merely from
file names. Findings carry evidence paths and conservative confidence labels.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".tox", "dist", "build",
    ".next", ".idea", ".vscode",
}
SOURCE_SUFFIXES = {".py"}
NON_PYTHON_SOURCE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".php", ".pyx", ".rb", ".rs", ".scala", ".sh",
    ".swift", ".ts", ".tsx", ".vue", ".svelte",
}
MARKER_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")


@dataclass(frozen=True)
class Finding:
    finding_id: str
    kind: str
    severity: str
    confidence: str
    subject: str
    evidence: tuple[str, ...]
    detail: str
    suggested_work: str


@dataclass(frozen=True)
class RepositoryModel:
    root: str
    scan_status: str
    file_count: int
    python_files: tuple[str, ...]
    test_files: tuple[str, ...]
    package_names: tuple[str, ...]
    imports: dict[str, tuple[str, ...]]
    python_symbols: tuple[tuple[str, str, str, int], ...]
    python_calls: tuple[tuple[str, str, str, int], ...]
    python_resolved_calls: tuple[tuple[str, str, str, str, str, int], ...]
    python_unresolved_calls: tuple[tuple[str, str, str, int, str], ...]
    python_imports: tuple[tuple[str, str, str, str, str, int, int], ...]
    python_resolved_imports: tuple[tuple[str, str, str, str, str, int], ...]
    python_unresolved_imports: tuple[tuple[str, str, str, str, int, str], ...]
    dependency_names: tuple[str, ...]
    findings: tuple[Finding, ...]
    errors: tuple[str, ...]
    model_sha256: str


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _iter_files(root: Path) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    errors: list[str] = []
    if not root.is_dir():
        return [], [f"repository root is not an accessible directory: {root}"]

    def record_walk_error(exc: OSError) -> None:
        errors.append(f"walk: {exc.filename or root}: {type(exc).__name__}: {exc}")

    for current, dirs, names in __import__("os").walk(
        root, topdown=True, followlinks=False, onerror=record_walk_error
    ):
        base = Path(current)
        dirs[:] = sorted(
            name for name in dirs
            if name not in EXCLUDED_DIRS and not (base / name).is_symlink()
        )
        for name in sorted(names):
            path = base / name
            if path.is_symlink():
                continue
            try:
                if path.is_file():
                    files.append(path)
            except OSError as exc:
                errors.append(f"{_relative(path, root)}: {type(exc).__name__}")
    return sorted(files), errors


def _read_pyproject(path: Path) -> tuple[dict[str, Any], list[str], list[str]]:
    if not path.exists():
        return {}, [], []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        project = data.get("project", {})
        if not isinstance(project, dict):
            return {}, [], ["pyproject.toml: [project] is not a table"]
        dependencies = project.get("dependencies", [])
        optional = project.get("optional-dependencies", {})
        names: set[str] = set()
        for value in dependencies if isinstance(dependencies, list) else []:
            if isinstance(value, str):
                names.add(re.split(r"[<>=!~;\[]", value, maxsplit=1)[0].strip())
        if isinstance(optional, dict):
            for values in optional.values():
                if isinstance(values, list):
                    for value in values:
                        if isinstance(value, str):
                            names.add(re.split(r"[<>=!~;\[]", value, maxsplit=1)[0].strip())
        return project, sorted(name for name in names if name), []
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        return {}, [], [f"pyproject.toml: {type(exc).__name__}: {exc}"]


def _extract_python_structure(tree: ast.AST, path: str) -> tuple[list[tuple[str, str, str, int]], list[tuple[str, str, str, int]]]:
    """Extract syntactic definitions and call sites without claiming resolution.

    Calls are observations, not proven runtime edges: dynamic dispatch,
    decorators, imports, and reflection can change their targets.
    """
    symbols: list[tuple[str, str, str, int]] = []
    calls: list[tuple[str, str, str, int]] = []
    scopes: list[str] = []

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            qualified = ".".join([*scopes, node.name])
            symbols.append((path, "function", qualified, node.lineno))
            scopes.append(node.name)
            self.generic_visit(node)
            scopes.pop()

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            qualified = ".".join([*scopes, node.name])
            symbols.append((path, "async_function", qualified, node.lineno))
            scopes.append(node.name)
            self.generic_visit(node)
            scopes.pop()

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            qualified = ".".join([*scopes, node.name])
            symbols.append((path, "class", qualified, node.lineno))
            scopes.append(node.name)
            self.generic_visit(node)
            scopes.pop()

        def visit_Call(self, node: ast.Call) -> None:
            caller = ".".join(scopes) if scopes else "<module>"
            try:
                callee = ast.unparse(node.func)
            except Exception:
                callee = type(node.func).__name__
            calls.append((path, caller, callee, node.lineno))
            self.generic_visit(node)

    Visitor().visit(tree)
    return symbols, calls



def _resolve_python_calls(
    symbols: list[tuple[str, str, str, int]],
    calls: list[tuple[str, str, str, int]],
    resolved_imports: list[tuple[str, str, str, str, str, int]] | None = None,
) -> tuple[
    list[tuple[str, str, str, str, str, int]],
    list[tuple[str, str, str, int, str]],
]:
    """Resolve only unambiguous lexical calls; preserve every other call as unknown.

    This deliberately does not claim runtime resolution across imports,
    monkey-patching, descriptors, decorators, reflection, or dynamic dispatch.
    """
    by_file_and_name: dict[tuple[str, str], list[tuple[str, str, str, int]]] = {}
    by_file_and_qualified: dict[tuple[str, str], tuple[str, str, str, int]] = {}
    for symbol in symbols:
        path, kind, qualified, line = symbol
        short_name = qualified.rsplit(".", 1)[-1]
        by_file_and_name.setdefault((path, short_name), []).append(symbol)
        by_file_and_qualified[(path, qualified)] = symbol

    # Imported function/class aliases are concrete cross-file edges only when
    # the import itself resolved to a repository file and the target symbol exists.
    imported_targets: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for source, target_path, _module, imported_name, local_name, _line in (resolved_imports or []):
        if imported_name:
            imported_targets.setdefault((source, local_name), []).append((target_path, imported_name))

    resolved: list[tuple[str, str, str, str, str, int]] = []
    unresolved: list[tuple[str, str, str, int, str]] = []
    for path, caller, callee, line in calls:
        target = None
        reason = "dynamic_or_external_target"

        if callee.isidentifier():
            candidates = by_file_and_name.get((path, callee), [])
            if len(candidates) == 1:
                target = candidates[0]
            elif len(candidates) > 1:
                reason = "ambiguous_local_definition"
            else:
                reason = "no_local_definition"
        elif callee.startswith(("self.", "cls.")) and caller:
            class_name = caller.split(".", 1)[0]
            method_name = callee.split(".", 1)[1]
            target = by_file_and_qualified.get((path, f"{class_name}.{method_name}"))
            reason = "receiver_method_not_resolved" if target is None else ""

        if target is None and callee.isidentifier():
            imported = imported_targets.get((path, callee), [])
            imported_symbols = [
                by_file_and_qualified[(target_path, target_name)]
                for target_path, target_name in imported
                if (target_path, target_name) in by_file_and_qualified
            ]
            if len(imported_symbols) == 1:
                target = imported_symbols[0]
            elif len(imported_symbols) > 1:
                reason = "ambiguous_imported_definition"
            elif imported:
                reason = "imported_symbol_not_found"

        if target is None:
            unresolved.append((path, caller, callee, line, reason))
        else:
            target_path, _kind, target_symbol, _definition_line = target
            resolved.append((path, caller, callee, target_path, target_symbol, line))

    return sorted(resolved), sorted(unresolved)


def _resolve_python_imports(imports, python_paths, symbols):
    """Resolve repository-local imports; leave external/ambiguous targets unknown."""
    module_to_path = {}
    for path in python_paths:
        pure = Path(path)
        module = ".".join(pure.parent.parts) if pure.name == "__init__.py" else ".".join(pure.with_suffix("").parts)
        module_to_path[module] = path
    symbols_by_module = {}
    for path, _kind, qualified, _line in symbols:
        pure = Path(path)
        module = ".".join(pure.parent.parts) if pure.name == "__init__.py" else ".".join(pure.with_suffix("").parts)
        symbols_by_module.setdefault(module, set()).add(qualified.split(".", 1)[0])
    resolved, unresolved = [], []
    for source, kind, module, imported_name, local_name, level, line in imports:
        base = module
        if level:
            parts = list(Path(source).parent.parts)
            if level > 1:
                parts = parts[:-(level - 1)] if level - 1 <= len(parts) else []
            base = ".".join([*parts, *([module] if module else [])])
        target_module, target_path = base, module_to_path.get(base)
        if kind == "from" and imported_name:
            submodule = ".".join(part for part in (base, imported_name) if part)
            if submodule in module_to_path:
                target_module, target_path = submodule, module_to_path[submodule]
            elif target_path and imported_name in symbols_by_module.get(base, set()):
                pass
            else:
                target_path = None
        if target_path:
            resolved.append((source, target_path, target_module, imported_name, local_name, line))
        else:
            unresolved.append((source, kind, base, imported_name, line, "external_or_unresolved"))
    return sorted(resolved), sorted(unresolved)


def understand_repository(root: Path) -> RepositoryModel:
    root = root.resolve()
    errors: list[str] = []
    findings: list[Finding] = []
    files, walk_errors = _iter_files(root)
    errors.extend(walk_errors)
    rel_files = {_relative(path, root): path for path in files}
    python_paths = sorted(path for path in rel_files if path.endswith(".py"))
    test_paths = sorted(
        path for path in python_paths
        if Path(path).name.startswith("test_")
        or Path(path).name.endswith("_test.py")
        or "tests/" in path.split("/")
    )
    packages = sorted(
        path.replace("/", ".") for path in rel_files
        if path.endswith("/__init__.py")
    )
    project_meta, dependencies, metadata_errors = _read_pyproject(root / "pyproject.toml")

    def add(kind: str, severity: str, confidence: str, subject: str,
            evidence: list[str], detail: str, suggested: str) -> None:
        identity = "\0".join([kind, subject, *sorted(evidence), detail])
        finding_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        findings.append(Finding(
            finding_id, kind, severity, confidence, subject,
            tuple(sorted(set(evidence))), detail, suggested,
        ))

    errors.extend(metadata_errors)
    if metadata_errors:
        add(
            "project_metadata_unreadable", "HIGH", "HIGH", "pyproject.toml",
            ["pyproject.toml"],
            "Project metadata exists but could not be parsed reliably: "
            + "; ".join(metadata_errors),
            "Repair pyproject.toml syntax or encoding, then rerun repository understanding.",
        )

    # Do not silently call a repository understood when executable source in
    # another language was observed but no parser/semantic analyzer handles it.
    unsupported_sources = sorted(
        path for path in rel_files
        if Path(path).suffix.lower() in NON_PYTHON_SOURCE_SUFFIXES
    )
    if unsupported_sources:
        languages = sorted({Path(path).suffix.lower() for path in unsupported_sources})
        errors.append(
            "source-language analysis incomplete for "
            + ", ".join(languages)
            + f": {len(unsupported_sources)} file(s) require a language-specific analyzer"
        )
        add(
            "source_language_analysis_unsupported", "HIGH", "HIGH",
            "non-python-source",
            unsupported_sources[:50],
            "Executable source files were observed in languages that this version "
            "does not parse or analyze: " + ", ".join(languages)
            + f". Files observed: {len(unsupported_sources)}.",
            "Add and validate a language-specific understanding adapter before "
            "using these files to plan autonomous repairs.",
        )

    if "README.md" not in rel_files and "README.rst" not in rel_files and "README" not in rel_files:
        add("documentation_entrypoint_missing", "MEDIUM", "HIGH", "README",
            [], "No root README file was observed.",
            "Create a factual project entrypoint from verified metadata and repository structure.")
    if "pyproject.toml" not in rel_files and "setup.py" not in rel_files and "setup.cfg" not in rel_files:
        add("python_project_metadata_missing", "MEDIUM", "MEDIUM", "python-packaging",
            python_paths[:20], "Python source exists but no common packaging metadata file was observed.",
            "Determine whether this repository is intended to be a distributable Python project before adding packaging metadata.")
    if python_paths and not test_paths:
        add("test_files_not_observed", "HIGH", "HIGH", "python-tests",
            python_paths[:20], "Python files exist but no conventional test file path was observed.",
            "Determine test strategy and add focused tests for externally observable behavior.")

    import_graph: dict[str, tuple[str, ...]] = {}
    python_symbols: list[tuple[str, str, str, int]] = []
    python_calls: list[tuple[str, str, str, int]] = []
    python_imports = []
    for rel in python_paths:
        path = rel_files[rel]
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel)
        except (OSError, UnicodeError, SyntaxError) as exc:
            add("python_source_unparseable", "HIGH", "HIGH", rel, [rel],
                f"Python source could not be parsed: {type(exc).__name__}: {exc}",
                "Repair the syntax or encoding failure, then rerun the repository analysis.")
            errors.append(f"{rel}: {type(exc).__name__}: {exc}")
            continue

        symbols, calls = _extract_python_structure(tree, rel)
        python_symbols.extend(symbols)
        python_calls.extend(calls)

        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
                for alias in node.names:
                    python_imports.append((rel, "import", alias.name, "", alias.asname or alias.name.split(".", 1)[0], 0, node.lineno))
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".", 1)[0])
                for alias in node.names:
                    python_imports.append((rel, "from", node.module or "", alias.name, alias.asname or alias.name, node.level, node.lineno))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                add("dynamic_code_execution", "MEDIUM", "HIGH", rel, [rel],
                    f"Use of {node.func.id}() was observed at line {node.lineno}.",
                    "Review whether dynamic code execution is required and constrain its inputs.")
        import_graph[rel] = tuple(sorted(imported))

        for line_number, line in enumerate(source.splitlines(), 1):
            match = MARKER_RE.search(line)
            if match:
                marker = match.group(1)
                add("unfinished_work_marker", "LOW", "HIGH", rel,
                    [rel], f"{marker} marker observed at line {line_number}.",
                    "Inspect the marked work and either complete it or document why it remains.")
        if rel not in test_paths and Path(rel).name != "__init__.py":
            stem = Path(rel).stem
            matching = [
                candidate for candidate in test_paths
                if Path(candidate).stem in {f"test_{stem}", f"{stem}_test"}
            ]
            if not matching and test_paths:
                add("module_without_matching_test_name", "LOW", "LOW", rel,
                    [rel, *test_paths[:10]],
                    "No conventionally named matching test file was observed; this does not prove missing coverage.",
                    "Review behavior-critical paths and add tests where coverage is absent.")

    if "LICENSE" not in rel_files and "LICENSE.md" not in rel_files and "LICENSE.txt" not in rel_files:
        add("license_file_not_observed", "LOW", "MEDIUM", "LICENSE",
            [], "No root LICENSE file was observed.",
            "Determine the intended licensing terms before adding a license file.")

    file_digests: list[tuple[str, str]] = []
    for name, path in sorted(rel_files.items()):
        try:
            file_digests.append((name, hashlib.sha256(path.read_bytes()).hexdigest()))
        except OSError as exc:
            errors.append(f"{name}: read failed: {type(exc).__name__}: {exc}")

    python_resolved_imports, python_unresolved_imports = _resolve_python_imports(
        python_imports, python_paths, python_symbols
    )
    python_resolved_calls, python_unresolved_calls = _resolve_python_calls(
        python_symbols, python_calls, python_resolved_imports
    )

    model_payload = {
        "files": file_digests,
        "python_files": python_paths,
        "test_files": test_paths,
        "packages": packages,
        "imports": {key: list(value) for key, value in sorted(import_graph.items())},
        "python_symbols": sorted(python_symbols),
        "python_calls": sorted(python_calls),
        "python_resolved_calls": python_resolved_calls,
        "python_unresolved_calls": python_unresolved_calls,
        "python_imports": sorted(python_imports),
        "python_resolved_imports": python_resolved_imports,
        "python_unresolved_imports": python_unresolved_imports,
        "dependencies": dependencies,
        "findings": [asdict(item) for item in sorted(findings, key=lambda x: x.finding_id)],
        "errors": sorted(errors),
    }
    model_hash = hashlib.sha256(
        json.dumps(model_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    status = "INCOMPLETE" if errors else "COMPLETE"
    return RepositoryModel(
        str(root), status, len(files), tuple(python_paths), tuple(test_paths),
        tuple(packages), import_graph, tuple(sorted(python_symbols)),
        tuple(sorted(python_calls)), tuple(python_resolved_calls),
        tuple(python_unresolved_calls), tuple(sorted(python_imports)),
        tuple(python_resolved_imports), tuple(python_unresolved_imports), tuple(dependencies),
        tuple(sorted(findings, key=lambda x: (x.severity, x.kind, x.subject))),
        tuple(sorted(errors)), model_hash,
    )


def model_as_dict(model: RepositoryModel) -> dict[str, Any]:
    result = asdict(model)
    result["findings"] = [asdict(item) for item in model.findings]
    result["imports"] = {key: list(value) for key, value in model.imports.items()}
    return result


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    model = understand_repository(args.repository)
    rendered = json.dumps(model_as_dict(model), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0 if model.scan_status == "COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())

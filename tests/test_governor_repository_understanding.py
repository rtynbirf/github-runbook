import tempfile
import unittest
from pathlib import Path

from scripts.governor_repository_understanding import understand_repository


class RepositoryUnderstandingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_builds_inventory_and_finds_missing_tests(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "sample"\ndependencies = ["requests>=2"]\n',
            encoding="utf-8",
        )
        (self.root / "engine.py").write_text("import json\nVALUE = 1\n", encoding="utf-8")
        model = understand_repository(self.root)
        self.assertEqual(model.scan_status, "COMPLETE")
        self.assertIn("engine.py", model.python_files)
        self.assertIn("requests", model.dependency_names)
        self.assertTrue(any(f.kind == "test_files_not_observed" for f in model.findings))

    def test_missing_repository_root_is_incomplete(self):
        missing = self.root / "does-not-exist"
        model = understand_repository(missing)
        self.assertEqual(model.scan_status, "INCOMPLETE")
        self.assertTrue(model.errors)
        self.assertEqual(model.file_count, 0)

    def test_detects_syntax_errors_and_marks_scan_incomplete(self):
        (self.root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
        model = understand_repository(self.root)
        self.assertEqual(model.scan_status, "INCOMPLETE")
        self.assertTrue(any(f.kind == "python_source_unparseable" for f in model.findings))

    def test_malformed_pyproject_marks_understanding_incomplete(self):
        (self.root / "pyproject.toml").write_text(
            '[project\nname = "broken"\n', encoding="utf-8"
        )
        model = understand_repository(self.root)
        self.assertEqual(model.scan_status, "INCOMPLETE")
        self.assertTrue(any(
            f.kind == "project_metadata_unreadable" for f in model.findings
        ))
        self.assertTrue(any("pyproject.toml" in error for error in model.errors))

    def test_non_python_source_prevents_false_complete_understanding(self):
        (self.root / "app.ts").write_text(
            "export const answer: number = 42;\n", encoding="utf-8"
        )
        model = understand_repository(self.root)
        self.assertEqual(model.scan_status, "INCOMPLETE")
        finding = next(
            item for item in model.findings
            if item.kind == "source_language_analysis_unsupported"
        )
        self.assertIn("app.ts", finding.evidence)
        self.assertTrue(any("language analysis incomplete" in error for error in model.errors))

    def test_detects_todo_and_dynamic_execution(self):
        (self.root / "module.py").write_text(
            "# TODO: finish this\neval('1 + 1')\n", encoding="utf-8"
        )
        model = understand_repository(self.root)
        kinds = {f.kind for f in model.findings}
        self.assertIn("unfinished_work_marker", kinds)
        self.assertIn("dynamic_code_execution", kinds)

    def test_extracts_function_class_and_syntactic_call_edges(self):
        (self.root / "engine.py").write_text(
            "class Worker:\n"
            "    def run(self):\n"
            "        return build(self.value)\n"
            "def build(value):\n"
            "    return normalize(value)\n",
            encoding="utf-8",
        )
        model = understand_repository(self.root)

        symbols = {(kind, name) for _, kind, name, _ in model.python_symbols}
        self.assertIn(("class", "Worker"), symbols)
        self.assertIn(("function", "Worker.run"), symbols)
        self.assertIn(("function", "build"), symbols)

        calls = {(caller, callee) for _, caller, callee, _ in model.python_calls}
        self.assertIn(("Worker.run", "build"), calls)
        self.assertIn(("build", "normalize"), calls)

    def test_resolves_unambiguous_local_calls_and_preserves_dynamic_unknowns(self):
        (self.root / "engine.py").write_text(
            "def normalize(value):\n"
            "    return value\n"
            "def build(value):\n"
            "    return normalize(value)\n"
            "def invoke(target):\n"
            "    return target()\n",
            encoding="utf-8",
        )
        model = understand_repository(self.root)
        self.assertIn(
            ("engine.py", "build", "normalize", "engine.py", "normalize", 4),
            model.python_resolved_calls,
        )
        self.assertIn(
            ("engine.py", "invoke", "target", 6, "no_local_definition"),
            model.python_unresolved_calls,
        )

    def test_call_inventory_is_explicitly_syntactic_not_claimed_as_resolution(self):
        (self.root / "dynamic.py").write_text(
            "def invoke(target):\n"
            "    return target()\n",
            encoding="utf-8",
        )
        model = understand_repository(self.root)
        self.assertIn(
            ("dynamic.py", "invoke", "target", 2),
            model.python_calls,
        )

    def test_model_hash_is_deterministic(self):
        (self.root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        first = understand_repository(self.root)
        second = understand_repository(self.root)
        self.assertEqual(first.model_sha256, second.model_sha256)

    def test_excludes_generated_and_dependency_directories(self):
        (self.root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        generated = self.root / "node_modules" / "ignored.py"
        generated.parent.mkdir()
        generated.write_text("raise RuntimeError()\n", encoding="utf-8")
        model = understand_repository(self.root)
        self.assertNotIn("node_modules/ignored.py", model.python_files)
        self.assertEqual(model.scan_status, "COMPLETE")


    def test_resolves_cross_file_python_imports(self):
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "pkg" / "helpers.py").write_text(
            "def normalize(value):\n    return value\n", encoding="utf-8"
        )
        (self.root / "app.py").write_text(
            "from pkg.helpers import normalize as clean\\n"
            "import pkg.helpers\\n",
            encoding="utf-8",
        )
        model = understand_repository(self.root)
        resolved = set(model.python_resolved_imports)
        self.assertIn(
            ("app.py", "pkg/helpers.py", "pkg.helpers", "normalize", "clean", 1),
            resolved,
        )
        self.assertIn(
            ("app.py", "pkg/helpers.py", "pkg.helpers", "", "pkg", 2),
            resolved,
        )

    def test_resolves_calls_through_imported_aliases_across_files(self):
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "pkg" / "helpers.py").write_text(
            "def normalize(value):\\n    return value\\n", encoding="utf-8"
        )
        (self.root / "app.py").write_text(
            "from pkg.helpers import normalize as clean\\n"
            "def build(value):\\n    return clean(value)\\n",
            encoding="utf-8",
        )
        model = understand_repository(self.root)
        self.assertIn(
            ("app.py", "build", "clean", "pkg/helpers.py", "normalize", 3),
            model.python_resolved_calls,
        )

    def test_resolves_relative_import_and_keeps_external_import_unknown(self):
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "pkg" / "helpers.py").write_text(
            "def normalize(value):\n    return value\n", encoding="utf-8"
        )
        (self.root / "pkg" / "service.py").write_text(
            "from .helpers import normalize\\nimport requests\\n",
            encoding="utf-8",
        )
        model = understand_repository(self.root)
        self.assertIn(
            ("pkg/service.py", "pkg/helpers.py", "pkg.helpers", "normalize", "normalize", 1),
            set(model.python_resolved_imports),
        )
        self.assertIn(
            ("pkg/service.py", "import", "requests", "", 2, "external_or_unresolved"),
            set(model.python_unresolved_imports),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

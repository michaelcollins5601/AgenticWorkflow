"""Read-only candidate discovery and conservative classification fixtures."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agentic_workflow.profile import Profile
from agentic_workflow.simplify_scan import FAST_FILES, scan


class ScannerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.knowledge = self.base / "knowledge"
        self.knowledge.mkdir()
        self.profile_path = self.base / "profile.json"
        (self.knowledge / "AGENTS.md").write_text("Project instructions\n", encoding="utf-8")
        self.data = {
            "schema_version": 1, "project_id": "scanner-fixture", "display_name": "Scanner fixture",
            "repository": str(self.repo), "knowledge_root": str(self.knowledge),
            "state_dir": str(self.base / "state"), "storage": "local",
            "document_paths": {"AGENTS.md": str(self.knowledge / "AGENTS.md")}, "spec_roots": [],
            "protected_branches": ["main"], "pr_base": "main",
            "simplify": {"mode": "auto", "protected_paths": [], "regenerable_files": {}, "validation_commands": []},
        }
        self.git("init", "-qb", "main")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True).stdout

    def add(self, name, content, *, tracked=True):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        if tracked:
            self.git("add", "--", name)
        return path

    def commit(self):
        self.git("commit", "-qm", "fixture")

    def profile(self):
        self.profile_path.write_text(json.dumps(self.data), encoding="utf-8")
        return Profile.load(self.profile_path)

    def scan(self, **options):
        return scan(self.profile(), self.repo, **{"deep": True, **options})

    def test_task_local_unused_literal_and_helper_with_live_code_retained(self):
        content = "def run():\n    _stale = 17\n    def _old():\n        return 5 * 4\n    _live = 3\n    return _live\n"
        path = self.add("src/main.py", content)
        self.commit()
        findings = self.scan(deep=False, paths={"src/main.py"})
        safe = [item for item in findings if item.risk == "safe"]
        self.assertEqual(len(safe), 1, findings)
        self.assertEqual(safe[0].kind, "python-local-unused")
        self.assertEqual(safe[0].replacement, b"def run():\n    _live = 3\n    return _live\n")
        self.assertEqual(path.read_text(), content)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_consecutive_private_scalar_duplicate_keeps_live_binding(self):
        source = "def f():\n    _value = 7\n    _value = 7\n    return _value\n"
        self.add("duplicate.py", source)
        self.add("different.py", "def f():\n    _value = 7\n    _value = 8\n    return _value\n")
        self.add("commented.py", "def f():\n    _value = 7  # preserve documentation\n    _value = 7\n    return _value\n")
        self.add("separated.py", "def f():\n    _value = 7\n    _intermediate = _value\n    _value = 7\n    return _intermediate\n")
        self.add("unused.py", "def f():\n    _dead = 7\n    _dead = 7\n    return 1\n")
        self.commit()
        safe = [item for item in self.scan() if item.risk == "safe"]
        self.assertEqual({item.path for item in safe}, {"duplicate.py", "unused.py"})
        replacements = {item.path: item.replacement for item in safe}
        self.assertEqual(replacements["duplicate.py"], b"def f():\n    _value = 7\n    return _value\n")
        self.assertEqual(replacements["unused.py"], b"def f():\n    return 1\n")

    def test_reflection_calls_and_comments_prevent_safe_edit(self):
        self.add("reflection.py", "def f():\n    _field = 1\n    return locals()\n")
        self.add("calls.py", "def f():\n    _field = 3\n    print('hi')\n    return 1\n")
        self.add("comments.py", "def f():\n    _field = 1  # important evidence\n    return 2\n")
        self.add("decorated.py", "def f():\n    @decorate\n    def _helper():\n        return 2\n    return 1\n")
        self.commit()
        self.assertFalse(any(item.risk == "safe" for item in self.scan()))

    def test_protected_and_other_dirty_not_safe(self):
        content = "def run():\n    _unused = 1\n    return 2\n"
        for path in ("src/dirty.py", "src/protected.py", "tests/example.py", "secrets/credentials.py", "docs/example.py"):
            self.add(path, content)
        self.commit()
        self.add("src/dirty.py", content.replace("1", "8"), tracked=False)
        self.add("untracked.py", content, tracked=False)
        self.data["simplify"]["protected_paths"] = ["src/protected.py"]
        findings = self.scan()
        self.assertFalse(any(item.risk == "safe" for item in findings), findings)
        self.assertTrue(all(item.path not in {"untracked.py", "docs/example.py", "tests/example.py", "secrets/credentials.py", "src/protected.py"} for item in findings))
        eligible = self.scan(deep=False, paths={"src/dirty.py"}, eligible_dirty={"src/dirty.py"})
        self.assertTrue(any(item.kind == "python-local-unused" and item.risk == "safe" for item in eligible))

    def test_only_explicit_task_owned_untracked_files_can_be_safe(self):
        self.add("tracked.py", "foo = 3\n")
        self.commit()
        self.add("new.py", "def f():\n    _unused = 4\n    return 1\n", tracked=False)
        self.assertFalse(self.scan(deep=False, paths={"new.py"}))
        findings = self.scan(deep=False, paths={"new.py"}, eligible_dirty={"new.py"})
        self.assertEqual([item.kind for item in findings if item.risk == "safe"], ["python-local-unused"])

    def test_exact_duplicate_copy_with_keeper_proof(self):
        keep = self.add("docs/guide.md", "# Guide\nHow to use the project.\n")
        copy = self.add("docs/guide-copy.md", keep.read_bytes())
        self.commit()
        findings = self.scan()
        safe = [item for item in findings if item.risk == "safe"]
        self.assertEqual(len(safe), 1, findings)
        self.assertEqual(safe[0].path, "docs/guide-copy.md")
        self.assertEqual(safe[0].kind, "document-duplicate")
        self.assertEqual(safe[0].witnesses, (("docs/guide.md", safe[0].digest),))
        self.assertIsNone(safe[0].replacement)
        self.assertTrue(copy.is_file())
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_duplicate_linked_or_dynamic_or_ambiguous_is_review(self):
        for name in ("guide.md", "guide-copy.md", "guide-old.md", "different.md"):
            self.add(f"docs/{name}", "Same information\n")
        self.add("src/main.py", "from pathlib import Path\nprint(list(Path('docs').glob('*.md')))\n")
        self.commit()
        self.assertFalse(any(item.risk == "safe" for item in self.scan()))
        self.add("src/main.py", "print('docs/guide-copy.md')\n")
        self.commit()
        findings = self.scan()
        self.assertFalse(any(item.risk == "safe" for item in findings))
        self.assertTrue(any(item.path == "docs/guide-copy.md" and item.risk == "review" for item in findings))

    def test_duplicate_linked_from_canonical_private_document_is_review(self):
        self.add("docs/guide.md", "Same information\n")
        self.add("docs/guide-copy.md", "Same information\n")
        self.commit()
        (self.knowledge / "AGENTS.md").write_text("See [guide](../repo/docs/guide-copy.md).\n")
        findings = self.scan()
        self.assertFalse(any(item.risk == "safe" for item in findings))
        self.assertTrue(any(item.path == "docs/guide-copy.md" for item in findings))
        self.assertTrue(all("AGENTS.md" not in " ".join(item.evidence) for item in findings))

    def test_review_candidates_for_top_level_and_dynamic_language_entries(self):
        self.add("a.py", "def _dead():\n    return 1\n\ndef _registered():\n    return 2\n")
        self.add("config.json", '{"target":"a:_registered"}\n')
        self.add("app.ts", "function _unused() { return 1; }\n")
        self.add("Service.cs", "class Service {\n  private int ObsoleteMethod() { return 2; }\n}\n")
        self.commit()
        findings = self.scan()
        symbols = {item.symbol for item in findings if item.risk == "review"}
        self.assertTrue({"_dead", "_unused", "ObsoleteMethod"} <= symbols, findings)
        self.assertNotIn("_registered", symbols)
        self.assertFalse(any(item.risk == "safe" for item in findings))

    def test_fast_limits_inventory_and_no_duplicates_or_regeneration(self):
        files = {f"src/f{index:02d}.py" for index in range(FAST_FILES + 5)}
        for name in files:
            self.add(name, "def f():\n    _unused = 1\n    return 4\n")
        self.add(".gitignore", "cache.tmp\n")
        self.commit()
        path = self.add("cache.tmp", "cached!", tracked=False)
        self.data["simplify"]["regenerable_files"] = {"cache.tmp": [sys.executable, "-c", "raise RuntimeError('do not run')", "{output}"]}
        with patch("agentic_workflow.simplify_scan.git_inventory", wraps=__import__("agentic_workflow.simplify_scan", fromlist=["git_inventory"]).git_inventory) as inventory:
            findings = self.scan(deep=False, paths=files | {"cache.tmp"})
        self.assertLessEqual(len(findings), FAST_FILES)
        self.assertIsNotNone(inventory.call_args.args[1])
        self.assertLessEqual(len(inventory.call_args.args[1]), FAST_FILES)
        self.assertFalse(any(item.kind == "regenerable" for item in findings))
        deep = self.scan()
        regeneration = [item for item in deep if item.kind == "regenerable"]
        self.assertEqual(len(regeneration), 1, deep)
        self.assertEqual(regeneration[0].risk, "safe")
        self.assertEqual(path.read_text(), "cached!")

    def test_fast_review_leads_are_quiet_and_stats_surface_limits(self):
        files = {f"src/f{index:02d}.py" for index in range(FAST_FILES + 3)}
        for name in files:
            self.add(name, "def _possibly_dynamic():\n    return 1\n")
        self.commit()
        stats = {}
        findings = self.scan(deep=False, paths=files, stats=stats)
        self.assertEqual(findings, [])
        self.assertEqual(stats["candidate_scope_total"], len(files))
        self.assertEqual(stats["inspected_files"], FAST_FILES)
        self.assertEqual(stats["skipped_files"], 3)
        self.assertTrue(stats["file_budget_exceeded"])
        self.assertFalse(stats["reference_proof_complete"])
        self.assertEqual(stats["findings_total"], 0)
        self.assertEqual(stats["findings_reported"], 0)

    def test_deep_stats_report_incomplete_large_reference(self):
        self.add("docs/guide.md", "Same information\n")
        self.add("docs/guide-copy.md", "Same information\n")
        self.add("large.txt", b"a" * (600 * 1024))
        self.commit()
        stats = {}
        findings = self.scan(stats=stats)
        self.assertTrue(stats["size_budget_exceeded"])
        self.assertEqual(stats["skipped_files"], 1)
        self.assertFalse(stats["reference_proof_complete"])
        self.assertTrue(any(item.kind == "duplicate-document" and item.risk == "review" for item in findings))

    def test_assume_unchanged_source_is_not_an_owned_edit(self):
        source = self.add("a.py", "def f():\n    _unused = 1\n    return 2\n")
        self.commit()
        self.git("update-index", "--assume-unchanged", "a.py")
        source.write_text("def f():\n    _unused = 9\n    return 3\n")
        self.assertFalse(self.scan(deep=False, paths={"a.py"}, eligible_dirty={"a.py"}))
        self.assertFalse(self.scan())

    def test_duplicate_with_unknown_ignored_artifact_is_review(self):
        self.add(".gitignore", "private-note.txt\n")
        self.add("docs/guide.md", "Same information\n")
        self.add("docs/guide-copy.md", "Same information\n")
        self.commit()
        self.add("private-note.txt", "Read docs/guide-copy.md", tracked=False)
        findings = self.scan()
        self.assertFalse(any(item.risk == "safe" for item in findings))
        self.assertTrue(any(item.kind == "duplicate-document" and item.risk == "review" for item in findings))

    def test_stable_ids_and_target_scope(self):
        self.add("a/f.py", "def f():\n    _unused = 1\n    return 2\n")
        self.add("b/g.py", "def f():\n    _unused = 1\n    return 2\n")
        self.commit()
        first = self.scan(target=self.repo / "a")
        second = self.scan(target=self.repo / "a")
        self.assertEqual([item.id for item in first], [item.id for item in second])
        self.assertTrue(first)
        self.assertTrue(all(item.path.startswith("a/") for item in first))
        with self.assertRaises(ValueError):
            self.scan(target=self.base / "knowledge")

    def test_symlink_and_unrelated_repository_rejected(self):
        original = self.add("src/main.py", "def f():\n    _unused = 1\n    return 2\n")
        (self.repo / "linked.py").symlink_to(original)
        self.git("add", "linked.py")
        self.commit()
        findings = self.scan()
        self.assertTrue(all(item.path != "linked.py" for item in findings))
        other = self.base / "other"
        other.mkdir()
        subprocess.run(["git", "-C", str(other), "init", "-qb", "main"], check=True)
        with self.assertRaises(ValueError):
            scan(self.profile(), other, deep=True)


if __name__ == "__main__":
    unittest.main()

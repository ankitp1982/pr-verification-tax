import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from impact import git_changed
from scan import assess, extract, main, resolve_commit


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        files = {
            "billing.py": "def charge(): return 1\n",
            "checkout.py": "from billing import charge\n",
            "test_checkout.py": "import checkout\n",
            "mobile.py": "def event_consumer(): pass\n",
            "pkg/__init__.py": "",
            "pkg/adapter.py": "from . import core\n",
            "pkg/core.py": "x = 1\n",
        }
        for name, source in files.items():
            path = self.repo / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(source)
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.graph = extract(self.repo, self.base)
        (self.repo / "billing.py").write_text("def charge(): return 2\n")
        self.commit("candidate")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], text=True, stderr=subprocess.PIPE
        )

    def commit(self, msg):
        self.git("add", ".")
        self.git("commit", "-qm", msg)

    def test_extract_and_traverse(self):
        result = assess(self.repo, self.base, "HEAD", self.graph)
        self.assertEqual(
            {n["path"] for n in result["affected"]},
            {"billing.py", "checkout.py", "test_checkout.py"},
        )
        self.assertEqual(result["recommended_tests"], ["test_checkout.py"])
        self.assertIn(
            {
                "source": "pkg/adapter.py",
                "target": "pkg/core.py",
                "kind": "static",
                "line": 1,
            },
            self.graph["edges"],
        )

    def test_runtime_adds_missing_consumer(self):
        runtime = {
            "revision": self.base,
            "edges": [
                {"source": "mobile.py", "target": "billing.py", "kind": "runtime"}
            ],
        }
        result = assess(self.repo, self.base, "HEAD", self.graph, runtime)
        self.assertEqual(
            {n["path"] for n in result["affected"]},
            {"billing.py", "checkout.py", "test_checkout.py", "mobile.py"},
        )

    def test_stale_graph_and_runtime_rejected(self):
        with self.assertRaisesRegex(ValueError, "graph revision"):
            git_changed(self.repo, self.base, "HEAD", graph_revision="unverified")
        self.assertEqual(
            git_changed(self.repo, self.base, "HEAD", graph_revision=self.base), ["billing.py"]
        )
        with self.assertRaisesRegex(ValueError, "graph revision"):
            assess(self.repo, "HEAD", "HEAD", self.graph)
        with self.assertRaisesRegex(ValueError, "runtime edges"):
            assess(
                self.repo,
                self.base,
                "HEAD",
                self.graph,
                {"revision": "wrong", "edges": []},
            )

    def test_snapshot_ignores_working_tree(self):
        (self.repo / "checkout.py").write_text("this is invalid syntax !!!")
        self.assertEqual(extract(self.repo, self.base), self.graph)

    def test_unresolved_and_new_file(self):
        (self.repo / "dynamic.py").write_text(
            "from importlib import import_module as load\nload('billing')\nimport absent_module\n"
        )
        self.commit("dynamic")
        result = assess(self.repo, self.base, "HEAD", self.graph)
        self.assertNotIn("dynamic.py", result["unmapped_changes"])
        self.assertEqual(
            {
                (item["line"], item["reason"])
                for item in result["unknowns"]
                if item["path"] == "dynamic.py"
            },
            {(2, "dynamic import"), (3, "unresolved import")},
        )
        self.assertEqual(result["coverage"], "incomplete")

    def test_head_only_consumer_keeps_its_own_witness(self):
        (self.repo / "head_only.py").write_text("from billing import charge\n")
        self.commit("new consumer")
        result = assess(self.repo, self.base, "HEAD", self.graph)
        entry = next(
            item for item in result["affected"] if item["path"] == "head_only.py"
        )
        self.assertEqual(
            [(w["snapshot"], w["revision"]) for w in entry["witnesses"]],
            [("candidate", self.git("rev-parse", "HEAD").strip())],
        )

    def test_witnesses_never_join_edges_from_different_commits(self):
        (self.repo / "relay.py").write_text("import billing\n")
        self.commit("base with relay")
        base = self.git("rev-parse", "HEAD").strip()
        graph = extract(self.repo, base)
        (self.repo / "relay.py").write_text("value = 1\n")
        (self.repo / "billing.py").write_text("def charge(): return 3\n")
        (self.repo / "consumer.py").write_text("import relay\n")
        self.commit("replace relay dependency and add consumer")
        # Isolate the impact of billing from the changes used to construct the two graphs.
        with patch("scan.changed_paths", return_value=["billing.py"]):
            result = assess(self.repo, base, "HEAD", graph)
        affected = {item["path"]: item for item in result["affected"]}
        self.assertNotIn("consumer.py", affected)
        self.assertEqual(
            [(w["snapshot"], w["revision"]) for w in affected["relay.py"]["witnesses"]],
            [("base", base)],
        )
        graph_by_sha = {
            sha: extract(self.repo, sha) for sha in [base, result["head_revision"]]
        }
        for item in result["affected"]:
            for witness in item["witnesses"]:
                keys = {
                    (edge["source"], edge["target"])
                    for edge in graph_by_sha[witness["revision"]]["edges"]
                }
                self.assertTrue(
                    all(
                        (hop["dependent"], hop["dependency"]) in keys
                        for hop in witness["steps"]
                    )
                )

    def test_aliased_dynamic_import_keeps_coverage_incomplete(self):
        (self.repo / "test_loader.py").write_text(
            "import importlib\nloader = importlib\nloader.import_module('billing')\n"
        )
        self.commit("loader")
        base = self.git("rev-parse", "HEAD").strip()
        (self.repo / "billing.py").write_text("def charge(): return 3\n")
        self.commit("charge")
        result = assess(self.repo, base, "HEAD", extract(self.repo, base))
        self.assertIn(
            {
                "path": "test_loader.py", "line": 3,
                "reason": "dynamic import", "revision": base,
            },
            result["unknowns"],
        )
        self.assertEqual(result["coverage"], "incomplete")

    def test_cli_keeps_base_when_ref_moves_during_extraction(self):
        head = self.git("rev-parse", "HEAD").strip()
        self.git("branch", "snapshot-base", self.base)

        def resolve_and_move(repo: pathlib.Path, ref: str) -> str:
            commit = resolve_commit(repo, ref)
            if ref == "snapshot-base":
                self.git("update-ref", "refs/heads/snapshot-base", head)
            return commit

        output = io.StringIO()
        with (
            patch("sys.argv", ["scan.py", str(self.repo), "snapshot-base", "HEAD"]),
            patch("scan.resolve_commit", side_effect=resolve_and_move) as resolve,
            redirect_stdout(output),
        ):
            main()
        self.assertEqual(
            [call.args[1] for call in resolve.call_args_list], ["snapshot-base", "HEAD"]
        )
        result = json.loads(output.getvalue())
        self.assertEqual(result["graph_revision"], self.base)
        self.assertEqual(result["head_revision"], head)
        self.assertEqual(result["changed"], ["billing.py"])

    def test_ref_moving_after_resolution_does_not_change_diff(self):
        original_head = self.git("rev-parse", "HEAD").strip()
        self.git("branch", "review", original_head)

        def resolve_and_move(repo: pathlib.Path, ref: str) -> str:
            commit = resolve_commit(repo, ref)
            if ref == "review":
                self.git("update-ref", "refs/heads/review", self.base)
            return commit

        with patch("scan.resolve_commit", side_effect=resolve_and_move):
            result = assess(self.repo, self.base, "review", self.graph)
        self.assertEqual(result["head_revision"], original_head)
        self.assertEqual(result["changed"], ["billing.py"])

    def test_runtime_metadata_and_repository(self):
        edge = {"source": "mobile.py", "target": "billing.py", "kind": "runtime"}
        runtime = {"repository": "demo", "revision": self.base, "edges": [edge]}
        with self.assertRaisesRegex(ValueError, "source reference"):
            assess(self.repo, self.base, "HEAD", self.graph, runtime, repository="demo")
        with self.assertRaisesRegex(ValueError, "match repository"):
            assess(
                self.repo, self.base, "HEAD", self.graph, runtime, repository="other"
            )
        edge["provenance"] = {
            "kind": "declared",
            "reference": "renewal event subscription",
        }
        report = assess(
            self.repo, self.base, "HEAD", self.graph, runtime, repository="demo"
        )
        entry = next(item for item in report["affected"] if item["path"] == "mobile.py")
        self.assertEqual(entry["witness"][0]["provenance"], edge["provenance"])
        with self.assertRaisesRegex(ValueError, "expected repository"):
            assess(self.repo, self.base, "HEAD", self.graph, runtime)

    def test_cli_reports_legacy_runtime_edge_as_incomplete(self):
        runtime_path = self.repo / "runtime.json"
        edge = {"source": "mobile.py", "target": "billing.py", "kind": "runtime"}
        runtime = {"revision": self.base, "edges": [edge]}
        runtime_path.write_text(json.dumps(runtime))
        output = subprocess.check_output(
            [sys.executable, str(pathlib.Path(__file__).with_name("scan.py")),
             str(self.repo), self.base, "HEAD", "--runtime", str(runtime_path)], text=True,
        )
        report = json.loads(output)
        self.assertIn("mobile.py", {entry["path"] for entry in report["affected"]})
        self.assertEqual(report["coverage"], "incomplete")
        self.assertIn(
            "legacy runtime edge without provenance",
            {item["reason"] for item in report["unknowns"]},
        )
        edge["provenance"] = {"kind": "declared", "reference": "fixture"}
        report = assess(self.repo, self.base, "HEAD", self.graph, runtime)
        self.assertEqual(report["coverage"], "incomplete")
        self.assertIn(
            "legacy runtime edge without repository",
            {item["reason"] for item in report["unknowns"]},
        )

    def test_pre_edit_cli_reads_only_the_base(self):
        (self.repo / "future.py").write_text("import billing\n")
        self.commit("future consumer")
        output = subprocess.check_output(
            [
                sys.executable,
                str(pathlib.Path(__file__).with_name("scan.py")),
                str(self.repo),
                self.base,
                "--planned",
                "billing.py",
            ],
            text=True,
        )
        result = json.loads(output)
        self.assertEqual(result["phase"], "pre-edit")
        self.assertNotIn("head_revision", result)
        self.assertEqual(result["graph_revision"], self.base)
        self.assertNotIn("future.py", {item["path"] for item in result["affected"]})


if __name__ == "__main__":
    unittest.main()

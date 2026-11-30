import json
import pathlib
import subprocess
import tempfile
import unittest

from impact import analyze, git_changed

GRAPH = json.loads(pathlib.Path(__file__).with_name("graph.json").read_text())


class ImpactTests(unittest.TestCase):
    def test_transitive_static(self):
        result = analyze(GRAPH, ["billing.py"])
        self.assertEqual(
            [n["path"] for n in result["affected"]],
            ["billing.py", "checkout.py", "web.py"],
        )
        self.assertEqual(len(result["affected"][-1]["witness"]), 2)

    def test_runtime_adds_consumer(self):
        result = analyze(GRAPH, ["billing.py"], True)
        self.assertIn("mobile.py", [n["path"] for n in result["affected"]])
        self.assertIn("test_mobile", result["recommended_tests"])

    def test_unmapped_is_not_safe(self):
        result = analyze(GRAPH, ["new.py", "billing.py"])
        self.assertEqual(result["coverage"], "incomplete")
        self.assertEqual(result["unmapped_changes"], ["new.py"])

    def test_cycle_terminates(self):
        graph = {
            **GRAPH,
            "edges": GRAPH["edges"]
            + [{"source": "billing.py", "target": "web.py", "kind": "static"}],
        }
        self.assertEqual(len(analyze(graph, ["billing.py"])["affected"]), 3)

    def test_bad_edge_rejected(self):
        graph = {
            **GRAPH,
            "edges": GRAPH["edges"]
            + [{"source": "ghost.py", "target": "billing.py", "kind": "static"}],
        }
        with self.assertRaises(ValueError):
            analyze(graph, ["billing.py"])

    def test_bad_kind_rejected(self):
        graph = {
            **GRAPH,
            "edges": GRAPH["edges"]
            + [{"source": "web.py", "target": "billing.py", "kind": "guess"}],
        }
        with self.assertRaises(ValueError):
            analyze(graph, ["billing.py"])

    def test_duplicate_node_rejected(self):
        with self.assertRaises(ValueError):
            analyze(
                {**GRAPH, "nodes": GRAPH["nodes"] + GRAPH["nodes"][:1]}, ["billing.py"]
            )

    def test_empty_diff(self):
        self.assertEqual(analyze(GRAPH, [])["affected"], [])

    def test_rename_retains_old_and_new_path(self):
        with tempfile.TemporaryDirectory() as tmp:

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", tmp, *args], stderr=subprocess.STDOUT
                )

            git("init", "-q")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "Test fixture")
            path = pathlib.Path(tmp)
            (path / "old name.py").write_text("x = 1\n")
            git("add", ".")
            git("commit", "-qm", "base")
            git("mv", "old name.py", "new name.py")
            git("commit", "-qm", "rename")
            self.assertEqual(
                sorted(git_changed(path, "HEAD~1", "HEAD")),
                ["new name.py", "old name.py"],
            )


if __name__ == "__main__":
    unittest.main()

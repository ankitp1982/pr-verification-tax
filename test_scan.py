import pathlib
import subprocess
import tempfile
import unittest

from impact import git_changed
from scan import assess, extract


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
            ["git", "-C", str(self.repo), *args], text=True, stderr=subprocess.STDOUT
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
            {"source": "pkg/adapter.py", "target": "pkg/core.py", "kind": "static"},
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
        (self.repo / "dynamic.py").write_text("__import__('billing')\n")
        self.commit("dynamic")
        result = assess(self.repo, self.base, "HEAD", self.graph)
        self.assertIn("dynamic.py", result["unmapped_changes"])
        self.assertTrue(extract(self.repo, "HEAD")["unknowns"])


if __name__ == "__main__":
    unittest.main()

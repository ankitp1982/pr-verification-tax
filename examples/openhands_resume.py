"""Show a test that static imports miss in the OpenHands resume path."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scan import assess, extract

SOURCE = "https://github.com/ankitp1982/openhands-eval-resume.git"
BASE = "ef72f41788be79f903467f088dbb75caeae0883b"
CONTRACT = "benchmarks/swebench/resume_contract.py"
TEST = "tests/test_eval_resume_contract.py"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", default=SOURCE, help="URL or local clone of the fork"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        repo = Path(scratch) / "source"
        subprocess.run(
            ["git", "clone", "-q", "--no-checkout", "--", args.source, str(repo)],
            check=True,
        )

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", str(repo), *args], text=True
            ).strip()

        git("checkout", "-q", "--detach", BASE)
        with (repo / CONTRACT).open("a") as file:
            file.write("\n# Example review change.\n")
        git("add", CONTRACT)
        head = git(
            "-c",
            "user.name=Example",
            "-c",
            "user.email=example@example.invalid",
            "commit-tree",
            git("write-tree"),
            "-p",
            BASE,
            "-m",
            "Example resume contract change",
        )

        graph = extract(str(repo), BASE)
        edge = {
            "source": TEST,
            "target": CONTRACT,
            "kind": "runtime",
            "provenance": {"kind": "declared", "reference": f"{TEST} at {BASE}"},
        }
        before = assess(str(repo), BASE, head, graph)
        overlay = {"repository": SOURCE, "revision": BASE, "edges": [edge]}
        after = assess(str(repo), BASE, head, graph, overlay, repository=SOURCE)
        added = set(after["recommended_tests"]) - set(before["recommended_tests"])
        witness = next(
            (item["witness"] for item in after["affected"] if item["path"] == TEST), []
        )
        if added != {TEST} or not witness or witness[0].get("kind") != "runtime":
            raise SystemExit(
                "Expected the runtime declaration to recover the contract test"
            )
        print(
            json.dumps(
                {
                    "base": BASE,
                    "change": CONTRACT,
                    "static_tests": before["recommended_tests"],
                    "added_test": TEST,
                    "witness": witness,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()

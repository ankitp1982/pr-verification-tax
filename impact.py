"""Trace a changed path through declared dependencies."""

import argparse
import collections
import json
import subprocess
from pathlib import Path


def analyze(graph: dict, changed: list[str], runtime: bool = False) -> dict:
    nodes = {}
    for node in graph["nodes"]:
        path = node["path"]
        if path in nodes:
            raise ValueError(f"duplicate node: {path}")
        nodes[path] = node
    reverse = collections.defaultdict(list)
    for edge in graph["edges"]:
        source, target, kind = edge["source"], edge["target"], edge["kind"]
        if source not in nodes or target not in nodes:
            raise ValueError(f"edge refers to unknown node: {source} -> {target}")
        if kind not in {"static", "runtime"}:
            raise ValueError(f"unknown edge kind: {kind}")
        if kind == "static" or runtime:
            reverse[target].append(edge)
    roots = sorted(set(changed))
    unknown = [path for path in roots if path not in nodes]
    evidence = {path: [] for path in roots if path in nodes}
    queue = collections.deque(evidence)
    while queue:
        target = queue.popleft()
        for edge in sorted(
            reverse[target], key=lambda entry: (entry["source"], entry["kind"])
        ):
            source = edge["source"]
            if source not in evidence:
                hop = {"dependent": source, "dependency": target, "kind": edge["kind"]}
                for field in ("line", "provenance"):
                    if field in edge:
                        hop[field] = edge[field]
                evidence[source] = evidence[target] + [hop]
                queue.append(source)
    return {
        "changed": roots,
        "affected": [{"path": p, "witness": evidence[p]} for p in sorted(evidence)],
        "recommended_tests": sorted(
            {t for p in evidence for t in nodes[p].get("tests", [])}
        ),
        "unmapped_changes": unknown,
        "mode": "static+runtime" if runtime else "static",
        "graph_revision": graph.get("revision"),
        "coverage": "incomplete" if unknown else "declared_edges_only",
    }


def resolve_commit(repo: str | Path, ref: str) -> str:
    raw = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "rev-parse",
            "--verify",
            "--end-of-options",
            ref + "^{commit}",
        ],
        stderr=subprocess.PIPE,
    )
    return raw.decode("ascii").strip()


def changed_paths(repo: str | Path, base_commit: str, head_commit: str) -> list[str]:
    raw = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--name-only",
            "--no-renames",
            "-z",
            base_commit,
            head_commit,
            "--",
        ],
        stderr=subprocess.PIPE,
    )
    return [
        part.decode("utf-8", errors="surrogateescape")
        for part in raw.split(b"\0")
        if part
    ]


def git_changed(
    repo: str | Path, base: str, head: str, *, graph_revision: str | None = None
) -> list[str]:
    base_sha = resolve_commit(repo, base)
    if graph_revision is not None and graph_revision != base_sha:
        raise ValueError("graph revision does not match base commit")
    return changed_paths(repo, base_sha, resolve_commit(repo, head))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--changed", nargs="+")
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--runtime", action="store_true")
    args = parser.parse_args()
    graph = json.loads(args.graph.read_text())
    if args.changed is not None:
        if args.repo or args.base:
            parser.error("choose --changed or --repo/--base")
        changed = args.changed
    else:
        if not args.repo or not args.base:
            parser.error("provide --changed or --repo and --base")
        try:
            changed = git_changed(
                args.repo, args.base, args.head, graph_revision=graph.get("revision") or ""
            )
        except ValueError as error:
            parser.error(str(error))
    print(json.dumps(analyze(graph, changed, args.runtime), indent=2))


if __name__ == "__main__":
    main()

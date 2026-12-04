"""Inspect committed Python imports and explain the likely impact of a change."""

import argparse
import ast
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

from impact import analyze, changed_paths, resolve_commit


def git(repo: str | Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], stderr=subprocess.PIPE
    )


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def python_blobs(repo: str | Path, commit: str) -> dict[str, str]:
    blobs = {}
    for item in git(repo, "ls-tree", "-rz", commit).split(b"\0"):
        if not item:
            continue
        metadata, raw_path = item.split(b"\t", 1)
        mode, _, blob = metadata.decode("ascii").split()
        if mode in {"100644", "100755"} and raw_path.endswith(b".py"):
            blobs[raw_path.decode("utf-8", "surrogateescape")] = blob
    return blobs


def extract_snapshot(repo: str | Path, commit: str) -> dict:
    blobs = python_blobs(repo, commit)
    modules = defaultdict(list)
    for path in blobs:
        modules[module_name(path)].append(path)
    edges = {}
    unknowns = []
    for path, blob in sorted(blobs.items()):
        try:
            tree = ast.parse(git(repo, "cat-file", "blob", blob), filename=path)
        except (SyntaxError, UnicodeError, ValueError) as exc:
            unknowns.append(
                {"path": path, "reason": "parse failure", "detail": str(exc)}
            )
            continue

        package = module_name(path).split(".") if module_name(path) else []
        if PurePosixPath(path).name != "__init__.py":
            package = package[:-1]
        nodes = list(ast.walk(tree))
        importers = {"__import__"}
        for node in nodes:
            if (
                isinstance(node, ast.ImportFrom) and not node.level and node.module == "importlib"
            ):
                importers.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "import_module"
                )

        for node in nodes:
            requests = []
            required = []
            if isinstance(node, ast.Import):
                required = [alias.name for alias in node.names]
                requests = required
            elif isinstance(node, ast.ImportFrom):
                if node.level > len(package):
                    unknowns.append(
                        {
                            "path": path,
                            "line": node.lineno,
                            "reason": "relative import outside package",
                        }
                    )
                    continue
                prefix = package[: len(package) - node.level + 1] if node.level else []
                base = ".".join(prefix + ([node.module] if node.module else []))
                required = [base] if node.module else []
                requests = [
                    base,
                    *(f"{base}.{alias.name}".strip(".") for alias in node.names),
                ]
            elif isinstance(node, ast.Call):
                func = node.func
                # A receiver may be an assigned alias. Keep these calls as coverage gaps.
                if (isinstance(func, ast.Name) and func.id in importers) or (
                    isinstance(func, ast.Attribute) and func.attr == "import_module"
                ):
                    unknowns.append(
                        {"path": path, "line": node.lineno, "reason": "dynamic import"}
                    )

            for requested in requests:
                parts = requested.split(".")
                for index in range(1, len(parts) + 1):
                    name = ".".join(parts[:index])
                    targets = modules.get(name, [])
                    if len(targets) > 1:
                        finding = {
                            "path": path,
                            "line": node.lineno,
                            "reason": "ambiguous import",
                            "module": name,
                        }
                        if finding not in unknowns:
                            unknowns.append(finding)
                    elif targets and targets[0] != path:
                        key = (path, targets[0])
                        edges[key] = min(edges.get(key, node.lineno), node.lineno)
            for name in required:
                if name not in modules and (
                    getattr(node, "level", 0)
                    or name.split(".")[0] not in sys.stdlib_module_names
                ):
                    unknowns.append(
                        {
                            "path": path,
                            "line": node.lineno,
                            "reason": "unresolved import",
                            "module": name,
                        }
                    )

    return {
        "revision": commit,
        "nodes": [
            {
                "path": path,
                "tests": [path] if PurePosixPath(path).name.startswith("test_") else [],
            }
            for path in sorted(blobs)
        ],
        "edges": [
            {"source": source, "target": target, "kind": "static", "line": line}
            for (source, target), line in sorted(edges.items())
        ],
        "unknowns": unknowns,
    }


def extract(repo: str | Path, ref: str) -> dict:
    return extract_snapshot(repo, resolve_commit(repo, ref))


def assess(
    repo: str | Path, base: str, head: str, graph: dict, runtime: dict | None = None
) -> dict:
    return _assess_snapshot(
        repo, resolve_commit(repo, base), resolve_commit(repo, head), graph, runtime
    )


def _assess_snapshot(
    repo: str | Path, sha: str, head_commit: str, graph: dict, runtime: dict | None
) -> dict:
    if graph.get("revision") != sha:
        raise ValueError("graph revision does not match base commit")
    if runtime is not None:
        if runtime.get("revision") != sha:
            raise ValueError("runtime edges do not match base commit")
        if any(e.get("kind") != "runtime" for e in runtime["edges"]):
            raise ValueError("runtime input may only supply runtime edges")
        graph = {**graph, "edges": graph["edges"] + runtime["edges"]}
    result = analyze(graph, changed_paths(repo, sha, head_commit), runtime is not None)
    result["head_revision"] = head_commit
    result["unknowns"] = graph.get("unknowns", [])
    if result["unknowns"]:
        result["coverage"] = "incomplete"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("base")
    parser.add_argument("head", nargs="?")
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    base = resolve_commit(args.repo, args.base)
    head = resolve_commit(args.repo, args.head) if args.head else None
    graph = extract_snapshot(args.repo, base)
    if head:
        graph = _assess_snapshot(
            args.repo,
            base,
            head,
            graph,
            json.loads(args.runtime.read_text()) if args.runtime else None,
        )
    elif args.runtime:
        parser.error("--runtime requires a candidate revision")
    print(json.dumps(graph, indent=2))


if __name__ == "__main__":
    main()

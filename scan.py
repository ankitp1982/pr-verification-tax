"""Extract a revision-bound Python import graph without executing repository code."""

import argparse
import ast
import json
import subprocess
from pathlib import PurePosixPath

from impact import analyze, git_changed


def git(repo: str, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args])


def revision(repo: str, ref: str) -> str:
    return (
        git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        .decode()
        .strip()
    )


def module_name(path: str) -> str:
    p = PurePosixPath(path)
    parts = list(p.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def extract(repo: str, ref: str) -> dict:
    sha = revision(repo, ref)
    paths = sorted(
        p.decode()
        for p in git(repo, "ls-tree", "-rz", "--name-only", sha).split(b"\0")
        if p.endswith(b".py")
    )
    modules = {module_name(p): p for p in paths if module_name(p)}
    edges, unknown = set(), []
    for path in paths:
        try:
            tree = ast.parse(git(repo, "show", f"{sha}:{path}"), filename=path)
        except (SyntaxError, UnicodeError) as exc:
            unknown.append({"path": path, "reason": str(exc)})
            continue
        package = module_name(path).split(".")
        if not path.endswith("/__init__.py"):
            package = package[:-1]
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level > len(package):
                    unknown.append(
                        {
                            "path": path,
                            "line": node.lineno,
                            "reason": "relative import outside package",
                        }
                    )
                    continue
                prefix = package[: len(package) - node.level + 1] if node.level else []
                base = ".".join(prefix + ([node.module] if node.module else []))
                names = [base] + [f"{base}.{a.name}".strip(".") for a in node.names]
            elif isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name)
                and node.func.id == "__import__"
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module"
            ):
                unknown.append(
                    {"path": path, "line": node.lineno, "reason": "dynamic import"}
                )
            for name in names:
                # Include package initializers where present as well as the imported module.
                parts = name.split(".")
                for i in range(1, len(parts) + 1):
                    target = modules.get(".".join(parts[:i]))
                    if target and target != path:
                        edges.add((path, target))
    return {
        "revision": sha,
        "nodes": [
            {
                "path": p,
                "tests": [p] if PurePosixPath(p).name.startswith("test_") else [],
            }
            for p in paths
        ],
        "edges": [
            {"source": a, "target": b, "kind": "static"} for a, b in sorted(edges)
        ],
        "unknowns": unknown,
    }


def assess(
    repo: str, base: str, head: str, graph: dict, runtime: dict | None = None
) -> dict:
    sha = revision(repo, base)
    if graph.get("revision") != sha:
        raise ValueError("graph revision does not match base commit")
    if runtime is not None:
        if runtime.get("revision") != sha:
            raise ValueError("runtime edges do not match base commit")
        if any(e.get("kind") != "runtime" for e in runtime["edges"]):
            raise ValueError("runtime input may only supply runtime edges")
        graph = {**graph, "edges": graph["edges"] + runtime["edges"]}
    result = analyze(graph, git_changed(repo, base, head), runtime is not None)
    result["head_revision"] = revision(repo, head)
    result["unknowns"] = graph.get("unknowns", [])
    if result["unknowns"]:
        result["coverage"] = "incomplete"
    return result


def main() -> None:
    import pathlib

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("base")
    parser.add_argument("head", nargs="?")
    parser.add_argument("--runtime", type=pathlib.Path)
    args = parser.parse_args()
    graph = extract(args.repo, args.base)
    if args.head:
        graph = assess(
            args.repo,
            args.base,
            args.head,
            graph,
            json.loads(args.runtime.read_text()) if args.runtime else None,
        )
    elif args.runtime:
        parser.error("--runtime requires a candidate revision")
    print(json.dumps(graph, indent=2))


if __name__ == "__main__":
    main()

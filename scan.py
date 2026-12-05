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


def snapshot_report(
    graph: dict, paths: list[str], runtime: dict | None, repository: str | None
) -> dict:
    unknowns = [*graph.get("unknowns", [])]
    if runtime:
        declared_repository = runtime.get("repository")
        if declared_repository is not None and repository is None:
            raise ValueError("repository-bound runtime input requires an expected repository")
        if repository is not None and declared_repository != repository:
            raise ValueError("runtime edges do not match repository")
        edges = runtime.get("edges")
        if not isinstance(edges, list):
            raise ValueError("runtime input requires an edges list")
        for edge in edges:
            if not isinstance(edge, dict) or edge.get("kind") != "runtime":
                raise ValueError("runtime input may only supply runtime edges")
            if declared_repository is None:
                unknowns.append(
                    {"path": edge["source"], "reason": "legacy runtime edge without repository"}
                )
            provenance = edge.get("provenance")
            if provenance is None and repository is None:
                unknowns.append(
                    {
                        "path": edge["source"],
                        "reason": "legacy runtime edge without provenance",
                    }
                )
            elif (
                not isinstance(provenance, dict)
                or provenance.get("kind") not in {"declared", "observed"}
                or not isinstance(provenance.get("reference"), str)
                or not provenance["reference"].strip()
            ):
                raise ValueError(
                    "runtime edge requires a declared or observed source reference"
                )
        graph = {**graph, "edges": [*graph["edges"], *edges]}
    result = analyze(graph, paths, runtime is not None)
    result["unknowns"] = unknowns
    selected = set(paths)
    result["direct_dependencies"] = [
        edge for edge in graph["edges"] if edge["source"] in selected
    ]
    if unknowns:
        result["coverage"] = "incomplete"
    return result


def assess(
    repo: str | Path,
    base: str,
    head: str,
    graph: dict,
    runtime: dict | None = None,
    *,
    repository: str | None = None,
) -> dict:
    return _assess_snapshot(
        repo, resolve_commit(repo, base), resolve_commit(repo, head), graph, runtime,
        repository=repository,
    )


def _assess_snapshot(
    repo: str | Path,
    base_commit: str,
    head_commit: str,
    graph: dict,
    runtime: dict | None,
    *,
    repository: str | None,
) -> dict:
    if graph.get("revision") != base_commit:
        raise ValueError("graph revision does not match base commit")
    if runtime is not None and runtime.get("revision") not in {
        base_commit,
        head_commit,
    }:
        raise ValueError("runtime edges do not match base or candidate commit")

    changed = changed_paths(repo, base_commit, head_commit)
    snapshots = {"base": graph}
    if head_commit != base_commit:
        snapshots["candidate"] = extract_snapshot(repo, head_commit)
    affected = {}
    tests = set()
    unmapped = set(changed)
    unknowns = []
    direct_dependencies = []
    for label, snapshot in snapshots.items():
        commit = snapshot["revision"]
        attached = (
            runtime if runtime is not None and runtime["revision"] == commit else None
        )
        paths = sorted(set(changed) & {node["path"] for node in snapshot["nodes"]})
        unmapped.difference_update(paths)
        report = snapshot_report(snapshot, paths, attached, repository)
        tests.update(report["recommended_tests"])
        unknowns.extend(
            {**finding, "revision": commit} for finding in report["unknowns"]
        )
        direct_dependencies.extend(
            {**edge, "snapshot": label, "revision": commit}
            for edge in report["direct_dependencies"]
        )
        for item in report["affected"]:
            combined = affected.setdefault(item["path"], {**item, "witnesses": []})
            combined["witnesses"].append(
                {"snapshot": label, "revision": commit, "steps": item["witness"]}
            )

    return {
        "phase": "candidate",
        "changed": changed,
        "affected": [affected[path] for path in sorted(affected)],
        "recommended_tests": sorted(tests),
        "unmapped_changes": sorted(unmapped),
        "mode": "static+runtime" if runtime is not None else "static",
        "graph_revision": base_commit,
        "head_revision": head_commit,
        "coverage": "incomplete" if unmapped or unknowns else "declared_edges_only",
        "unknowns": unknowns,
        "direct_dependencies": direct_dependencies,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("base")
    parser.add_argument("head", nargs="?")
    parser.add_argument("--planned", action="append", metavar="PATH")
    parser.add_argument("--runtime", type=Path)
    parser.add_argument(
        "--repository", help="Repository identifier declared by the runtime input"
    )
    args = parser.parse_args()
    if args.head and args.planned:
        parser.error("choose a candidate revision or --planned paths")
    if args.runtime and not (args.head or args.planned):
        parser.error("--runtime requires a candidate revision or --planned paths")

    try:
        base_commit = resolve_commit(args.repo, args.base)
        head_commit = resolve_commit(args.repo, args.head) if args.head else None
        graph = extract_snapshot(args.repo, base_commit)
        runtime = json.loads(args.runtime.read_text()) if args.runtime else None
        if args.runtime and not isinstance(runtime, dict):
            raise ValueError("runtime input must be a JSON object")
        if head_commit:
            result = _assess_snapshot(
                args.repo,
                base_commit,
                head_commit,
                graph,
                runtime,
                repository=args.repository,
            )
        elif args.planned:
            if runtime is not None and runtime.get("revision") != base_commit:
                raise ValueError("pre-edit runtime edges must match base commit")
            result = {
                "phase": "pre-edit",
                **snapshot_report(graph, args.planned, runtime, args.repository),
            }
        else:
            result = graph
    except (
        OSError,
        subprocess.CalledProcessError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        parser.exit(2, f"scan: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

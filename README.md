# PR verification tax

Given a declared dependency graph and changed paths, trace reverse dependencies and list tests to inspect. Every reported path carries a witness. Unmapped changes remain visible. Static traversal and optional runtime edges can be compared against the same fixture.

## Try it on the OpenHands resume contract

From a checkout with Python 3.12 or newer and Git:

```sh
python3 examples/openhands_resume.py
```

The example changes one file in a temporary checkout of the [pinned OpenHands fork](https://github.com/ankitp1982/openhands-eval-resume/tree/ef72f41788be79f903467f088dbb75caeae0883b).
The static scan suggests three tests. Adding a [declared runtime edge](examples/openhands_resume.py)
recovers `tests/test_eval_resume_contract.py`, which loads the contract by path with
`spec_from_file_location`. The output shows the added test and the edge that found it.
Use `--source /path/to/local/clone` to run against a clone you already have.

```sh
python -m unittest -v
python impact.py graph.json --changed billing.py
python impact.py graph.json --changed billing.py --runtime
```

Edges run from a dependent to its dependency. Runtime edges are supplied explicitly. The declared graph works with explicit changed paths. In Git mode, the supplied graph revision must match the resolved base commit. Use the snapshot scanner below to build a graph from committed source.

## Extract from a Git snapshot

```sh
python scan.py /path/to/repo HEAD~1 > graph-at-base.json
python scan.py /path/to/repo HEAD~1 HEAD
python scan.py /path/to/repo HEAD~1 HEAD --runtime runtime-edges.json
```

`scan.py` reads committed Python sources rather than working-tree files. It resolves repo-root Python module imports and relative imports, and records recognized dynamic imports or parse errors as unknowns. Runtime input must declare the same base commit and use the graph's `source`, `target`, `kind: runtime` edge format. The analyzer is file-level, not a call graph: custom package roots, generated clients, reflection, non-Python code and unobserved runtime relationships can be missed. New files outside the base graph are explicitly unmapped.

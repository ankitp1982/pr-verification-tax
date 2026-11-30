# PR verification tax

Given a declared dependency graph and changed paths, trace reverse dependencies and list tests to inspect. Every reported path carries a witness. Unmapped changes remain visible. Static traversal and optional runtime edges can be compared against the same fixture.

```sh
python -m unittest -v
python impact.py graph.json --changed billing.py
python impact.py graph.json --changed billing.py --runtime
python impact.py graph.json --repo /path/to/repo --base HEAD~1
```

Edges run from a dependent to its dependency. Runtime edges are supplied explicitly. This first version does not extract ASTs or traces, validate the graph revision against a repository, or prove that tests cover a change. The fixture demonstrates traversal, not real-repository recall. The next increment adds extraction and revision binding.

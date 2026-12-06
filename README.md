# PR verification tax

When a Python change moves or removes a module, finding downstream tests by filename can miss callers. This CLI inspects committed imports and shows the paths connecting changed files to consumers. Run it before editing to see the likely impact of a planned file change, or after editing to review a candidate against an exact commit.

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

## Inspect a change

```sh
python -m unittest discover -q
python scan.py /path/to/repo HEAD~1 --planned billing.py
python scan.py /path/to/repo HEAD~1 HEAD
python scan.py /path/to/repo HEAD~1
```

The pre-edit report includes the pinned base revision, tests suggested by the import graph, and dependencies of the planned paths. The candidate report follows each revision separately. A witness always names the commit on which its hops exist. This keeps a removed relationship on the base side and a newly added one on the candidate side. Existing references alone can also be analyzed with `python impact.py graph.json --changed billing.py`.

### Why witnesses stay on one revision

In [PR #4](https://github.com/ankitp1982/pr-verification-tax/pull/4), the regression
removes `relay -> billing` and adds `consumer -> relay` in the same commit. A
union of both import graphs invents a `consumer -> relay -> billing` path. A
candidate-only graph drops the base-side warning for `relay`. Walking each
snapshot separately keeps that warning and gives each witness a commit a
reviewer can inspect.

```sh
python3 -m unittest test_scan.SnapshotTests.test_witnesses_never_join_edges_from_different_commits
```

## Include an event consumer

A runtime JSON file can add edges for a particular commit. It takes a repository identifier, full revision, and edges with source, target, kind, and provenance. Each runtime edge names a declared or observed source reference. Pass `--runtime runtime-edges.json --repository example` to attach it. A declaration can explain why a consumer is in the report. An observed edge should identify the observation that produced it. Older files without a repository or provenance still work and are reported as incomplete.

Dynamic imports, unresolved non-standard-library names, and unsupported changed paths remain visible. The scanner understands tracked, repository-root Python modules and does not execute repository code. A suggested test is a review lead. Run the relevant checks before trusting a change.

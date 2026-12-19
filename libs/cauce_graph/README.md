# cauce-graph

Install with `python -m pip install ./libs/cauce_graph` (Python 3.11+, Pydantic 2).

```python
from cauce_graph import build_graph

graph = build_graph(".")
for node in graph.nodes:
    print(node.id, graph.callers(node.id), graph.callees(node.id))
affected = graph.impact(["src/api/", "tests/test_api.py"])
print(graph.slice(affected, budget=3500))
```

Python and JavaScript use separate graphs because module IDs can coincide.
Queries use `module:qualname` IDs. Direct neighbors include resolved callbacks.
Impact includes all nodes under the given repository-relative paths and their
transitive callers. Slices follow input order, omit nested duplicates and count
headers and line numbers in the character budget. Treat graphs as snapshots.
Restore with `CodeGraph.model_validate_json(data).bind(root)` before slicing.
Rebuild after edits because slices use current source lines.

For JS/TS, build the parser image once from this directory with
`docker build -t cauce-graph-node:5.7.2 cauce_graph/js`. Use
`from cauce_graph import build_js_graph` and `build_js_graph(root)`.
Only a JSON manifest goes to the offline container. No checkout is mounted.
Both builders default to 5,000 files, 1 MB each and 50 MB total.
Inspect `graph.skipped` and `graph.truncated` for omissions.

Optional `cauce_graph.reach.find_paths(graph, changed, entries=..., sinks=...)`
accepts EntryPoint and SinkHit records from `cauce_graph.schemas.graph`.
Only this analysis considers weak method matches. No security catalog is required.

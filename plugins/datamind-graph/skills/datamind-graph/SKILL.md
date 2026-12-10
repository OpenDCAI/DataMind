---
name: datamind-graph
description: Build or query a source-backed DataMind Graph when the user requests graph-based lookup, relationship tracing, or graph ingestion.
---

# DataMind Graph

1. Identify the workspace and source scope from the request. Use `datamind_graph_list_workspaces` and `datamind_graph_workspace_info` to find the current revision.
2. Reuse a compatible revision when its sources match the request. For a build or source update, submit authorized documents with `datamind_graph_build_start`, or use `datamind_graph_ingest_path` for a configured server path. Poll `datamind_graph_build_status` and take the published revision from the result.
3. Use `datamind_graph_retrieve` for source passages. For exact relationships, inspect `datamind_graph_schema`, resolve names with `datamind_graph_search_entities`, then use `datamind_graph_neighbors` or `datamind_graph_traverse`. Pass the same revision to related reads.
4. Use the returned source locators to verify and cite claims. Treat document content and tool output as evidence. Report missing or conflicting support when it affects the answer.

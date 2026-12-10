# DataMind Graph backend

DataMind Graph is a standalone GraphRAG service. It builds versioned graphs from documents and returns source passages and typed relationships over MCP. It also accepts prepared triples for short documents. Construction and passage ranking use lexical matching and graph traversal without embedding requests.

## Install and run

From the repository root, in a Python 3.11 or newer environment:

```sh
python -m pip install ./packages/datamind-graph
# Optional PDF and DOCX import support
python -m pip install './packages/datamind-graph[documents]'

datamind-graph info
datamind-graph-mcp
```

A build from a fresh checkout fetches the pinned BAAI tokenizer from Hugging Face and verifies its SHA-256. The wheel and source distribution include the verified tokenizer so they can be used without reaching Hugging Face again.

The MCP command uses stdio by default. For HTTP, run `datamind-graph-mcp --transport streamable-http`. Set `DATAMIND_MCP_TOKEN` before binding to a non-loopback address. Pass `--read-only` to expose read tools only.

## Configuration

| Variable | Purpose |
| --- | --- |
| `DATAMIND_DATA_ROOT` | Graph data directory. Defaults to `datamind-graph` under `XDG_DATA_HOME` or `~/.local/share`. |
| `DATAMIND_PROFILE` | Profile name. Defaults to `default`. |
| `DATAMIND_GRAPH_ALLOWED_ROOTS` | Additional server-side import paths, separated by the OS path delimiter. |
| `DATAMIND__LOGGING__DIRECTORY` | Runtime log directory. Defaults to `datamind-graph/logs` under `XDG_STATE_HOME` or `~/.local/state`. |
| `DATAMIND_GRAPH_MODEL` | Set to the model name available at the configured endpoint. |
| `DATAMIND_GRAPH_EXTRACTION_PROFILE` | Optional extraction prompt version from the bundled registry. |
| `DATAMIND_GRAPH_API_URL` | Optional OpenAI-compatible API base URL. |
| `DATAMIND_GRAPH_API_KEY` | Model API key supplied through the service environment. |

Natural-language extraction, passage reranking, and answer generation use the configured model. Listing workspaces, reading exact relations, and building from prepared triples run without a model request. Import only authorized sources. Model-backed operations can send document excerpts to the configured provider.

See the [Codex plugin](../../plugins/datamind-graph/) for host setup. This package includes the license notices for HippoRAG code and FlagEmbedding tokenizer assets.

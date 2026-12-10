# DataMind Graph for Codex

DataMind Graph adds graph construction, relationship lookup, and source-backed retrieval to Codex. The plugin connects to the standalone [Graph backend](../../packages/datamind-graph/).

## Local backend

1. Install the backend from the repository root with `python -m pip install ./packages/datamind-graph`.
2. Make `datamind-graph-mcp` available on Codex's `PATH`, or set `DATAMIND_GRAPH_MCP_EXECUTABLE` to its executable path.
3. From the repository root, register and install the plugin:

   ```sh
   codex plugin marketplace add "$PWD"
   codex plugin add datamind-graph@datamind-plugins
   ```

Other MCP hosts can run `datamind-graph-mcp` as a stdio server directly.

## Remote backend over SSH

Install the backend on the remote machine and make `datamind-graph-mcp` available in its non-interactive `PATH`. Set `DATAMIND_GRAPH_SSH_HOST` in the host environment to your configured SSH alias. The launcher streams MCP over SSH using your existing SSH configuration and authentication. Set the backend's model and storage configuration on the machine that runs it.

## Non-interactive Codex with a model gateway

Batch jobs can run `codex exec` and connect to DataMind Graph over MCP. Configure the model gateway and the Graph server in the Codex runtime. This setup does not require marketplace registration.

1. Install the [Graph backend](../../packages/datamind-graph/) and start it in a separate process on the Codex host:

   ```sh
   datamind-graph-mcp --transport streamable-http --host 127.0.0.1 --port 18890
   ```

2. Merge the following settings into `config.toml` in the Codex user's `.codex` directory. Replace the example model and URL with those of a gateway that supports the Responses API, and supply the key through `CODEX_GATEWAY_API_KEY` in the Codex process environment.

   ```toml
   model = "your-model"
   model_provider = "gateway"

   [model_providers.gateway]
   name = "Model gateway"
   base_url = "https://gateway.example.com/v1"
   env_key = "CODEX_GATEWAY_API_KEY"
   wire_api = "responses"

   [mcp_servers.datamind_graph]
   url = "http://127.0.0.1:18890/mcp"
   required = true
   # bearer_token_env_var = "DATAMIND_MCP_TOKEN"
   ```

   If the Graph service has `DATAMIND_MCP_TOKEN` set, enable `bearer_token_env_var` and supply the same token to the Codex process. For hosts on separate machines, use an authenticated HTTPS endpoint or forward the loopback port over SSH. Set any Graph model credentials, such as `DATAMIND_GRAPH_API_KEY`, on the Graph service separately.

3. From the target repository, run a Graph task:

   ```sh
   codex exec "List the published DataMind Graph workspaces."
   ```

A direct request to a model endpoint does not load Codex plugins. Use a running Codex client to execute jobs with its configured Graph tools. See the [Codex non-interactive mode guide](https://developers.openai.com/codex/noninteractive) and [MCP configuration guide](https://developers.openai.com/codex/mcp).

## Use

Ask Codex to build a graph for authorized sources, look up an exact relationship, or retrieve source passages for a question. The plugin can reuse published revisions and returns source locators for verification.

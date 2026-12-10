#!/bin/sh
set -eu

if [ -n "${DATAMIND_GRAPH_SSH_HOST:-}" ]; then
    exec ssh -T -o BatchMode=yes -o ConnectTimeout=10 -- "$DATAMIND_GRAPH_SSH_HOST" datamind-graph-mcp
fi

backend=${DATAMIND_GRAPH_MCP_EXECUTABLE:-datamind-graph-mcp}
if ! command -v "$backend" >/dev/null 2>&1; then
    printf '%s\n' 'Install the DataMind Graph backend or set DATAMIND_GRAPH_MCP_EXECUTABLE.' >&2
    exit 127
fi
exec "$backend"

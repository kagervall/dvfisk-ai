#!/usr/bin/env bash
# Start the SERS MCP server on stdio.
#
# Prefers the repository virtualenv (which has the MCP SDK installed), falls
# back to python3. stdout belongs to the MCP transport, so every message here
# goes to stderr.
#
#   datasets/sers/run_mcp.sh
#   dvfisk-mcp sers
#
# Environment:
#   SERS_DB, SERS_OFFLINE, SERS_ALLOW_REFRESH -- see docs/sers/agents.md
#   DVFISK_PYTHON (or legacy SERS_PYTHON) -- interpreter override
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"

python="${DVFISK_PYTHON:-${SERS_PYTHON:-}}"
if [[ -z "$python" ]]; then
    if [[ -x "$repo/.venv/bin/python" ]]; then
        python="$repo/.venv/bin/python"
    else
        python="python3"
    fi
fi

if ! "$python" -c "import mcp" >/dev/null 2>&1; then
    echo "sers-mcp: $python cannot import the mcp package." >&2
    echo "sers-mcp: run 'python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'" >&2
    exit 1
fi

export PYTHONPATH="$repo${PYTHONPATH:+:$PYTHONPATH}"
exec "$python" -m datasets.sers.mcp_server "$@"

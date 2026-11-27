#!/usr/bin/env bash
# Start the KUL MCP server on stdio.
#
#   datasets/kul/run_mcp.sh
#   dvfisk-mcp kul
#
# Environment:
#   KUL_DB, KUL_OFFLINE, KUL_ALLOW_REFRESH -- see docs/kul/agents.md
#   DVFISK_PYTHON -- interpreter override
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"

python="${DVFISK_PYTHON:-}"
if [[ -z "$python" ]]; then
    if [[ -x "$repo/.venv/bin/python" ]]; then
        python="$repo/.venv/bin/python"
    else
        python="python3"
    fi
fi

if ! "$python" -c "import mcp" >/dev/null 2>&1; then
    echo "kul-mcp: $python cannot import the mcp package." >&2
    echo "kul-mcp: run 'python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'" >&2
    exit 1
fi

export PYTHONPATH="$repo${PYTHONPATH:+:$PYTHONPATH}"
exec "$python" -m datasets.kul.mcp_server "$@"

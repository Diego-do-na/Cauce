"""``python -m core.mcp`` (from orchestration/): run the Cauce MCP server on stdio."""

import sys

from .server import main

sys.exit(main())

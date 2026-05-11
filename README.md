# biomodels-mcp

An MCP (Model Context Protocol) server that wraps the [EBI BioModels](https://biomodels.org) REST API so coding agents can search, inspect, and download systems-biology models without leaving the chat.

Built with the official Python MCP SDK ([FastMCP](https://github.com/modelcontextprotocol/python-sdk)) on stdio transport.

## Setup

Requires [`uv`](https://github.com/astral-sh/uv) (Python >= 3.12).

```bash
cd biomodels-mcp
uv sync
```

Smoke-test that the server runs:

```bash
uv run biomodels-mcp          # waits for MCP frames on stdin; Ctrl+C to exit
uv run python -m biomodels_mcp
uv run python server.py       # source-checkout compatibility shim
uv run mcp dev src/biomodels_mcp/server.py
```

## Agent registration

Use the packaged `biomodels-mcp` console script as the stable entry point. Run these commands from inside this directory.

Register with Claude Code:

```bash
claude mcp add biomodels -- uv --directory "$PWD" run biomodels-mcp
claude mcp list
```

Register with Codex:

```bash
codex mcp add biomodels -- uv --directory "$PWD" run biomodels-mcp
codex mcp list
```

For other MCP-compatible harnesses, configure a stdio server with this shape:

```json
{
  "mcpServers": {
    "biomodels": {
      "type": "stdio",
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/absolute/path/to/biomodels-mcp",
        "biomodels-mcp"
      ],
      "env": {}
    }
  }
}
```

## Tools

All tools are async, return JSON-shaped dicts (or a path string for downloads), and degrade to `{"error": ...}` rather than raising on HTTP/network failures.

| Tool | Signature | Purpose |
|---|---|---|
| `search_models` | `(query: str, offset: int = 0, num_results: int = 10, curated_only: bool = False) -> dict` | Free-text Lucene search over BioModels; `curated_only` appends `AND curationstatus:"Manually curated"`. |
| `get_model_info` | `(model_id: str) -> dict` | Full metadata: publication, taxonomy, MIRIAM annotations, available formats, history. |
| `list_model_files` | `(model_id: str) -> dict` | Returns `{main, additional}` arrays of downloadable files (SBML, BioPAX, MATLAB, XPP ODE, PDF, SED-ML, ...). |
| `download_model_file` | `(model_id: str, filename: str, save_dir: str = "./biomodels_downloads") -> str` | Streams a file to disk and returns its absolute path. |
| `get_model_sbml` | `(model_id: str, max_chars: int = 50000) -> dict` | Fetches the latest SBML; head/tail truncation kicks in past `max_chars` so multi-MB models don't flood the chat. |
| `search_parameters` | `(query: str, num_results: int = 10) -> dict` | Searches the BioModels parameter index (kinetic constants, rate laws, reactions). |

Notes:
- The upstream `/search` and `/parameterSearch/search` endpoints have a minimum page size of 10. The server requests at least 10 from the API and trims client-side.
- Bogus model IDs cause BioModels to redirect to `/login/auth`. The server detects this and returns a structured 404 instead.
- `download_model_file` uses streaming so multi-MB files do not get loaded into memory.

## Example prompts

Once registered, try these in your coding agent:

1. **Search:** "Use the biomodels MCP to find curated models of the cell cycle in human cells, then summarise the top 3 by publication."
2. **Metadata lookup:** "Look up BIOMD0000000012 on biomodels and give me the title, authors, journal, and the MIRIAM cross-references in the model-level annotations."
3. **Download + inspect:** "Find the Goldbeter cell cycle model on biomodels, download the SBML to ./biomodels_downloads, and tell me how many species and reactions it defines."

## Project layout

```
biomodels-mcp/
  src/biomodels_mcp/  # installable Python package
  server.py           # source-checkout compatibility shim
  pyproject.toml      # uv-managed project
  .mcp.json           # local stdio MCP config example
  samples/            # Example API responses captured during development
  README.md
```

## Acknowledgements

Powered by the [BioModels Database](https://biomodels.org) at EMBL-EBI. Cite the database when publishing work that uses these models -- see https://biomodels.org/about for citation details.

# biomodels-mcp

MCP server that exposes the [EBI BioModels Database](https://www.ebi.ac.uk/biomodels/)
for programmatic search and inspection of published mathematical/mechanistic models
from Claude Code (or any MCP client).

## Install

Requires Python 3.11+.

```bash
# Clone and install with uv (recommended)
cd biomodels-mcp
uv sync

# Or with pip
pip install -e .
```

### Dependencies

- `mcp` -- MCP Python SDK (FastMCP, stdio transport)
- `biomodels` -- Official BioModels REST API client (file downloads, metadata)
- `python-libsbml` -- SBML parsing for model components and annotations

## Register with Claude Code

```bash
claude mcp add biomodels -- uv run --directory /path/to/biomodels-mcp python -m biomodels_mcp
```

This writes to `.mcp.json` in your project. Restart Claude Code to pick up the server.

## Tools

### 1. `search_biomodels`

Search BioModels by keyword or ontology identifier.

```
search_biomodels(query="TNF signaling", num_results=5)
```

```json
{
  "matches": 17,
  "models": [
    {
      "model_id": "MODEL2502170001",
      "name": "Hayashi2013 - TNF-induced Signaling Dynamics (Model A)",
      "format": "SBML",
      "submitter": "Sanjana Balaji Kuttae",
      "url": "https://www.biomodels.org/MODEL2502170001"
    }
  ]
}
```

Also works with ontology IDs: `search_biomodels(query="P01375")` (UniProt TNF),
`search_biomodels(query="GO:0006954")` (inflammatory response).

### 2. `get_model_info`

Full metadata for a model: name, description, publication, curation status,
modelling approach, contributors, and model-level MIRIAM annotations.

```
get_model_info(model_id="BIOMD0000000900")
```

Returns publication details (DOI, authors, journal, year), curation status
(`CURATED` / `Non-curated`), modelling approach (ODE, logical, etc.),
and model-level annotations (taxonomy, GO terms, disease ontology).

### 3. `get_model_files`

List all files attached to a model.

```
get_model_files(model_id="BIOMD0000000900")
```

```json
[
  {"name": "Bianca2013.xml", "description": "SBML L2V4 Representation of ...", "size_bytes": 36425},
  {"name": "Bianca2013-matlab.m", "description": "Auto-generated Matlab file.", "size_bytes": 5953},
  {"name": "Bianca2013.sedml", "description": "SEDML L1V2 Representation of ...", "size_bytes": 14354}
]
```

### 4. `download_sbml`

Download the main SBML XML file as a string.

```
download_sbml(model_id="BIOMD0000000900")
```

Returns the raw XML. Useful for manual inspection or feeding into simulation tools.

### 5. `get_model_components`

Parse the SBML and return structured biological components.

```
get_model_components(model_id="BIOMD0000000900")
```

```json
{
  "model_id": "BIOMD0000000900",
  "compartments": [{"id": "compartment", "name": "compartment", "size": 1.0}],
  "species": [
    {"id": "C", "name": "C", "compartment": "compartment", "initial_concentration": 1.0},
    {"id": "B", "name": "B", "compartment": "compartment", "initial_concentration": 1.0},
    {"id": "T", "name": "T", "compartment": "compartment", "initial_concentration": 1.0}
  ],
  "reactions": [
    {"id": "Formation_of_cancer_cell", "name": "Formation of cancer cell", "reactants": [], "products": [{"species": "C"}]},
    {"id": "Removal_of_cancer_cell_by_the_action_of_B_cell_and_T_cell", "name": "...", "reactants": [{"species": "C"}], "modifiers": ["B", "T"]}
  ],
  "parameters": [
    {"id": "alpha_1", "name": "alpha_1", "value": 0.05, "constant": true}
  ],
  "summary": {"num_compartments": 1, "num_species": 3, "num_reactions": 6, "num_parameters": 10}
}
```

### 6. `get_model_annotations`

Extract MIRIAM/CV-term annotations from the SBML, mapping each element to its
ontology cross-references (UniProt, ChEBI, GO, Reactome, etc.).

```
get_model_annotations(model_id="BIOMD0000000407")
```

```json
{
  "model_id": "BIOMD0000000407",
  "annotations": {
    "_model": [
      {"qualifier": "isDescribedBy", "resource_uri": "http://identifiers.org/pubmed/22204418", "identifier": "22204418"}
    ],
    "TNFR_E": [
      {"qualifier": "isVersionOf", "resource_uri": "http://identifiers.org/uniprot/P19438", "identifier": "P19438"}
    ],
    "TNF_E": [
      {"qualifier": "isVersionOf", "resource_uri": "http://identifiers.org/uniprot/P01375", "identifier": "P01375"}
    ]
  },
  "summary": {"annotated_elements": 51, "total_annotations": 109}
}
```

## Caching

Responses from `get_model_info` and `get_model_files` are cached to disk at
`~/.cache/biomodels-mcp/` with a 7-day TTL. BioModels content changes rarely,
so this avoids redundant API calls when querying many models in a session.

To clear the cache:

```bash
rm -rf ~/.cache/biomodels-mcp/
```

The `biomodels` client also caches downloaded files (SBML, metadata) separately
at its own cache path (`~/.cache/biomodels/` or platform equivalent).

## Notes and quirks

- **No official rate limit** is documented by EBI BioModels, but be respectful.
  The caching layer helps. If you're querying 20+ models, the cache means only
  the first call per model hits the API.

- **Model ID formats**: Both `BIOMD0000000900` and `BIOMD900` work -- the client
  zero-pads automatically.

- **Search returns at most `num_results` models** (default 10). The `matches`
  field in the response tells you the total number of hits if you need to paginate.

- **Non-SBML models**: A small number of BioModels entries use formats other than
  SBML (e.g. VCML, CellML). The `download_sbml`, `get_model_components`, and
  `get_model_annotations` tools assume SBML and will fail on non-SBML models.
  Check the `format` field from `search_biomodels` or `get_model_info` first.

- **Annotation coverage varies**: Curated models (BIOMD* prefix) typically have
  rich MIRIAM annotations. Non-curated models (MODEL* prefix) may have sparse
  or no annotations.

- **The `_model` key** in annotation results refers to model-level annotations
  (taxonomy, disease, GO terms) as opposed to element-level annotations.

## Design decisions

- **Reuses the `biomodels` PyPI client** for file downloads and metadata (it
  handles caching via `pooch` internally). Search and model info endpoints are
  called directly via `urllib` since the client doesn't wrap them.

- **All tools return JSON strings** (not dicts/lists) so the MCP protocol
  delivers a single text block per response rather than expanding collections
  into multiple blocks.

- **`python-libsbml`** is used for SBML parsing rather than XML/xpath because
  it handles all SBML levels/versions and provides proper accessor methods for
  CV terms, species references, and kinetic laws.

"""BioModels MCP Server — exposes the EBI BioModels Database via MCP tools."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import biomodels as bm
import libsbml
from mcp.server.fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
BIOMODELS_API = "https://www.ebi.ac.uk/biomodels"
CACHE_DIR = Path.home() / ".cache" / "biomodels-mcp"

# ---------------------------------------------------------------------------
# Disk cache
# ---------------------------------------------------------------------------

def _cache_path(namespace: str, key: str) -> Path:
    safe = hashlib.sha256(key.encode()).hexdigest()[:16]
    return CACHE_DIR / namespace / f"{safe}.json"


def _cache_get(namespace: str, key: str, max_age_s: int = 86400 * 7) -> dict | None:
    p = _cache_path(namespace, key)
    if not p.exists():
        return None
    if time.time() - p.stat().st_mtime > max_age_s:
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _cache_put(namespace: str, key: str, data: dict) -> None:
    p = _cache_path(namespace, key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------

def _api_get_json(path: str) -> dict:
    """GET a BioModels REST endpoint, return parsed JSON.

    Raises a readable error on HTTP failure.
    """
    url = f"{BIOMODELS_API}{path}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"BioModels API error: HTTP {exc.code} for {url}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"BioModels API connection error for {url}: {exc.reason}"
        ) from exc


# ---------------------------------------------------------------------------
# SBML helper (shared by components + annotations tools)
# ---------------------------------------------------------------------------

def _get_sbml_doc(model_id: str) -> libsbml.SBMLDocument:
    """Download and parse the main SBML file for a model."""
    model_id = bm.common.fix_id(model_id)
    meta = bm.get_metadata(model_id)
    main_file = meta.files[0]
    path = bm.get_file(main_file)
    reader = libsbml.SBMLReader()
    doc = reader.readSBML(str(path))
    if doc.getNumErrors(libsbml.LIBSBML_SEV_ERROR) > 0:
        errors = doc.getErrorLog().toString()
        raise RuntimeError(f"SBML parse errors for {model_id}:\n{errors}")
    return doc


def _extract_cv_terms(element: libsbml.SBase) -> list[dict]:
    """Extract MIRIAM/CV-term annotations from an SBML element."""
    annotations = []
    for i in range(element.getNumCVTerms()):
        cv = element.getCVTerm(i)
        qt = cv.getQualifierType()
        if qt == libsbml.BIOLOGICAL_QUALIFIER:
            qualifier = libsbml.BiolQualifierType_toString(
                cv.getBiologicalQualifierType()
            )
        elif qt == libsbml.MODEL_QUALIFIER:
            qualifier = libsbml.ModelQualifierType_toString(
                cv.getModelQualifierType()
            )
        else:
            qualifier = "unknown"
        for j in range(cv.getNumResources()):
            uri = cv.getResourceURI(j)
            # Parse identifiers.org URIs: http://identifiers.org/uniprot/P01375
            parts = uri.rstrip("/").rsplit("/", 1)
            identifier = parts[-1] if len(parts) > 1 else uri
            annotations.append({
                "qualifier": qualifier,
                "resource_uri": uri,
                "identifier": identifier,
            })
    return annotations


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

mcp = FastMCP(
    "biomodels",
    instructions="Search and inspect mathematical models from the EBI BioModels Database",
)


# --- Tool (a): search_biomodels -------------------------------------------

@mcp.tool()
def search_biomodels(query: str, num_results: int = 10) -> str:
    """Search BioModels for mathematical/mechanistic models.

    Returns a JSON array of matching models with their ID, name, format, and submitter.
    Supports keyword queries (e.g. "TNF signaling", "NLRP3 inflammasome")
    as well as ontology identifiers (e.g. "GO:0006954", "P01375").
    """
    data = _api_get_json(
        f"/search?query={urllib.request.quote(query)}"
        f"&offset=0&numResults={num_results}&format=json"
    )
    results = []
    for m in data.get("models", []):
        results.append({
            "model_id": m["id"],
            "name": m["name"],
            "format": m.get("format", "unknown"),
            "submitter": m.get("submitter", "unknown"),
            "url": m.get("url", ""),
        })
    return json.dumps({"matches": data.get("matches", 0), "models": results}, indent=2)


# --- Tool (b): get_model_info ---------------------------------------------

@mcp.tool()
def get_model_info(model_id: str) -> str:
    """Get full metadata for a BioModels model.

    Returns name, description, format, publication info, curation status,
    modelling approach, contributors, and model-level annotations.
    """
    model_id = bm.common.fix_id(model_id)
    cached = _cache_get("model_info", model_id)
    if cached is not None:
        return json.dumps(cached, indent=2, ensure_ascii=False)

    data = _api_get_json(f"/{model_id}?format=json")
    result = {
        "model_id": model_id,
        "name": data.get("name"),
        "description": data.get("description", ""),
        "format": data.get("format"),
        "publication": data.get("publication"),
        "curation_status": data.get("curationStatus"),
        "modelling_approach": data.get("modellingApproach"),
        "model_tags": data.get("modelTags", []),
        "contributors": data.get("contributors"),
        "first_published": data.get("firstPublished"),
        "submission_id": data.get("submissionId"),
        "model_level_annotations": data.get("modelLevelAnnotations", []),
    }
    _cache_put("model_info", model_id, result)
    return json.dumps(result, indent=2, ensure_ascii=False)


# --- Tool (c): get_model_files --------------------------------------------

@mcp.tool()
def get_model_files(model_id: str) -> str:
    """List all files attached to a BioModels model.

    Returns the file name, description, and size for each file
    (main SBML file listed first, then supplementary files).
    """
    model_id = bm.common.fix_id(model_id)
    cached = _cache_get("model_files", model_id)
    if cached is not None:
        return json.dumps(cached, indent=2, ensure_ascii=False)

    meta = bm.get_metadata(model_id)
    result = []
    for f in meta.files:
        result.append({
            "name": f.name,
            "description": f.description,
            "size_bytes": f.size,
        })
    _cache_put("model_files", model_id, result)
    return json.dumps(result, indent=2, ensure_ascii=False)


# --- Tool (d): download_sbml ----------------------------------------------

@mcp.tool()
def download_sbml(model_id: str) -> str:
    """Download the main SBML XML file for a BioModels model.

    Returns the raw SBML XML as a string. This is the primary model
    definition file (typically the first/main file in the model archive).
    """
    model_id = bm.common.fix_id(model_id)
    meta = bm.get_metadata(model_id)
    main_file = meta.files[0]
    path = bm.get_file(main_file)
    return path.read_text(encoding="utf-8")


# --- Tool (e): get_model_components ---------------------------------------

@mcp.tool()
def get_model_components(model_id: str) -> str:
    """Parse the SBML model and return its biological components.

    Returns compartments, species, reactions, and parameters — each with
    their SBML ID and human-readable display name.
    """
    doc = _get_sbml_doc(model_id)
    model = doc.getModel()

    compartments = []
    for i in range(model.getNumCompartments()):
        c = model.getCompartment(i)
        compartments.append({
            "id": c.getId(),
            "name": c.getName() or c.getId(),
            "spatial_dimensions": c.getSpatialDimensions(),
            "size": c.getSize() if c.isSetSize() else None,
        })

    species = []
    for i in range(model.getNumSpecies()):
        s = model.getSpecies(i)
        species.append({
            "id": s.getId(),
            "name": s.getName() or s.getId(),
            "compartment": s.getCompartment(),
            "initial_concentration": (
                s.getInitialConcentration() if s.isSetInitialConcentration() else None
            ),
            "initial_amount": (
                s.getInitialAmount() if s.isSetInitialAmount() else None
            ),
            "boundary_condition": s.getBoundaryCondition(),
        })

    reactions = []
    for i in range(model.getNumReactions()):
        r = model.getReaction(i)
        reactants = [
            {"species": sr.getSpecies(), "stoichiometry": sr.getStoichiometry()}
            for sr in (r.getReactant(j) for j in range(r.getNumReactants()))
        ]
        products = [
            {"species": sr.getSpecies(), "stoichiometry": sr.getStoichiometry()}
            for sr in (r.getProduct(j) for j in range(r.getNumProducts()))
        ]
        modifiers = [r.getModifier(j).getSpecies() for j in range(r.getNumModifiers())]
        reactions.append({
            "id": r.getId(),
            "name": r.getName() or r.getId(),
            "reversible": r.getReversible(),
            "reactants": reactants,
            "products": products,
            "modifiers": modifiers,
        })

    parameters = []
    for i in range(model.getNumParameters()):
        p = model.getParameter(i)
        parameters.append({
            "id": p.getId(),
            "name": p.getName() or p.getId(),
            "value": p.getValue() if p.isSetValue() else None,
            "units": p.getUnits() if p.isSetUnits() else None,
            "constant": p.getConstant(),
        })

    return json.dumps({
        "model_id": bm.common.fix_id(model_id),
        "compartments": compartments,
        "species": species,
        "reactions": reactions,
        "parameters": parameters,
        "summary": {
            "num_compartments": len(compartments),
            "num_species": len(species),
            "num_reactions": len(reactions),
            "num_parameters": len(parameters),
        },
    }, indent=2, ensure_ascii=False)


# --- Tool (f): get_model_annotations --------------------------------------

@mcp.tool()
def get_model_annotations(model_id: str) -> str:
    """Extract MIRIAM/CV-term annotations from an SBML model.

    Returns a mapping from SBML element ID to a list of annotation entries,
    each with qualifier, resource_uri, and identifier. Use this to find
    which species are tagged with UniProt IDs (e.g. P01375 for TNF),
    ChEBI IDs, GO terms, Reactome pathways, etc.
    """
    doc = _get_sbml_doc(model_id)
    model = doc.getModel()
    result: dict[str, list[dict]] = {}

    # Model-level annotations
    model_annotations = _extract_cv_terms(model)
    if model_annotations:
        result["_model"] = model_annotations

    # Compartments
    for i in range(model.getNumCompartments()):
        el = model.getCompartment(i)
        terms = _extract_cv_terms(el)
        if terms:
            result[el.getId()] = terms

    # Species
    for i in range(model.getNumSpecies()):
        el = model.getSpecies(i)
        terms = _extract_cv_terms(el)
        if terms:
            result[el.getId()] = terms

    # Reactions
    for i in range(model.getNumReactions()):
        el = model.getReaction(i)
        terms = _extract_cv_terms(el)
        if terms:
            result[el.getId()] = terms

    # Parameters
    for i in range(model.getNumParameters()):
        el = model.getParameter(i)
        terms = _extract_cv_terms(el)
        if terms:
            result[el.getId()] = terms

    return json.dumps({
        "model_id": bm.common.fix_id(model_id),
        "annotations": result,
        "summary": {
            "annotated_elements": len(result),
            "total_annotations": sum(len(v) for v in result.values()),
        },
    }, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

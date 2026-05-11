"""BioModels MCP server.

Wraps the EBI BioModels REST API (https://biomodels.org) so a Claude Code
session can search, inspect, and download systems-biology models without
leaving the chat. Exposes its tools over MCP stdio via FastMCP.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from mcp.server.fastmcp import Context, FastMCP

BASE_URL = "https://biomodels.org"
USER_AGENT = "biomodels-mcp/0.1 (+https://github.com/anthropics/claude-code; FastMCP wrapper for EBI BioModels)"
HTTP_TIMEOUT = 30.0

# BioModels /search and /parameterSearch enforce a minimum numResults of 10.
# We always request at least this many and trim client-side so callers can
# ask for fewer results without surprise.
_MIN_API_PAGE = 10

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass
class AppContext:
    client: httpx.AsyncClient


@asynccontextmanager
async def lifespan(_server: FastMCP) -> AsyncIterator[AppContext]:
    async with httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        follow_redirects=True,
    ) as client:
        yield AppContext(client=client)


mcp = FastMCP("biomodels", lifespan=lifespan)


def _client(ctx: Context) -> httpx.AsyncClient:
    return ctx.request_context.lifespan_context.client


def _err(message: str, *, url: str | None = None, status: int | None = None, **extra) -> dict:
    out: dict = {"error": message}
    if url is not None:
        out["url"] = url
    if status is not None:
        out["status"] = status
    out.update(extra)
    return out


async def _get_json(client: httpx.AsyncClient, path: str, params: dict | None = None) -> dict:
    """GET a JSON endpoint, returning either the parsed body or a structured error dict.

    Never raises into the MCP layer — the LLM gets a dict it can reason about.
    """
    try:
        resp = await client.get(path, params=params)
    except httpx.TimeoutException:
        return _err("request timed out", url=path)
    except httpx.HTTPError as exc:
        return _err(f"HTTP error: {exc!s}", url=path)

    final_url = str(resp.url)
    if "/login/auth" in final_url:
        return _err(
            "not found (BioModels redirected to login, indicating the model id is unknown or private)",
            url=str(resp.request.url),
            status=404,
        )
    if resp.status_code == 404:
        return _err("not found (404)", url=str(resp.request.url), status=404)
    if resp.status_code >= 400:
        return _err(
            f"HTTP {resp.status_code}",
            url=str(resp.request.url),
            status=resp.status_code,
            body=resp.text[:500],
        )
    ctype = resp.headers.get("content-type", "")
    if "html" in ctype.lower():
        return _err(
            "BioModels returned HTML instead of JSON (resource likely does not exist)",
            url=final_url,
            status=resp.status_code,
        )
    try:
        return resp.json()
    except ValueError:
        return _err(
            "response was not valid JSON",
            url=final_url,
            status=resp.status_code,
            body=resp.text[:500],
        )


def _validate_model_id(model_id: str) -> str | None:
    if not model_id or not _MODEL_ID_RE.match(model_id):
        return f"invalid model_id {model_id!r}; expected something like 'BIOMD0000000012'"
    return None


@mcp.tool()
async def search_models(
    query: str,
    ctx: Context,
    offset: int = 0,
    num_results: int = 10,
    curated_only: bool = False,
) -> dict:
    """Free-text search across the BioModels database.

    Searches model name, description, MIRIAM annotations, taxonomy, etc.
    Use Lucene-style query syntax for advanced filters (e.g. `MAPK AND
    organism:"Homo sapiens"`).

    Args:
        query: Search text (e.g. "cell cycle", "repressilator", "MAPK").
        offset: Zero-based offset into the result set for pagination.
        num_results: Max models to return (1-100). The upstream API has a
            minimum page of 10, so smaller requests are trimmed client-side.
        curated_only: If True, restrict to manually curated models by
            appending `AND curationstatus:"Manually curated"` to the query.

    Returns:
        Dict with keys: `matches` (total hits), `models` (list of
        `{id, name, format, submitter, submissionDate, url}`),
        `facets` (filter facets), and `queryParameters`.
    """
    if not query or not query.strip():
        return _err("query must be a non-empty string")
    if num_results < 1:
        return _err("num_results must be >= 1")
    if offset < 0:
        return _err("offset must be >= 0")

    effective_query = query
    if curated_only:
        effective_query = f'{query} AND curationstatus:"Manually curated"'

    api_num = max(num_results, _MIN_API_PAGE)
    params = {
        "query": effective_query,
        "numResults": api_num,
        "offset": offset,
        "format": "json",
    }
    data = await _get_json(_client(ctx), "/search", params=params)
    if "error" in data:
        return data

    models = data.get("models", []) or []
    if num_results < len(models):
        models = models[:num_results]
    return {
        "matches": data.get("matches"),
        "models": models,
        "facets": data.get("facets"),
        "queryParameters": data.get("queryParameters"),
    }


@mcp.tool()
async def get_model_info(model_id: str, ctx: Context) -> dict:
    """Fetch full metadata for a single BioModels entry.

    Args:
        model_id: BioModels accession, e.g. "BIOMD0000000012" or "MODEL1109160000".

    Returns:
        Dict with the model's name, description, format, publication
        (journal/title/authors/year), files (main + additional summaries),
        history (revisions), curationStatus, modellingApproach, contributors,
        and modelLevelAnnotations (MIRIAM cross-references to taxonomy, GO,
        ChEBI, etc.).
    """
    if msg := _validate_model_id(model_id):
        return _err(msg)
    return await _get_json(_client(ctx), f"/{model_id}", params={"format": "json"})


@mcp.tool()
async def list_model_files(model_id: str, ctx: Context) -> dict:
    """List every downloadable file attached to a model.

    Each file entry includes its name, description, mimeType, fileSize,
    and md5/sha1/sha256 checksums. Pass any of these names to
    `download_model_file`.

    Args:
        model_id: BioModels accession, e.g. "BIOMD0000000012".

    Returns:
        Dict `{main: [...], additional: [...]}`. `main` is typically the
        canonical SBML file; `additional` includes auto-generated formats
        (BioPAX, MATLAB/Octave, XPP ODE, PDF, PNG/SVG reaction graphs,
        VCML, SED-ML, etc.).
    """
    if msg := _validate_model_id(model_id):
        return _err(msg)
    return await _get_json(
        _client(ctx), f"/model/files/{model_id}", params={"format": "json"}
    )


@mcp.tool()
async def download_model_file(
    model_id: str,
    filename: str,
    ctx: Context,
    save_dir: str = "./biomodels_downloads",
) -> str:
    """Stream a model file to local disk and return the absolute path.

    Use this for any non-trivial payload (full SBML, PDFs, COMBINE
    archives) instead of pulling them into the chat.

    Args:
        model_id: BioModels accession.
        filename: Exact `name` from `list_model_files` (e.g.
            "BIOMD0000000012_url.xml" or "BIOMD0000000012.pdf").
        save_dir: Local directory to save into; created if absent.

    Returns:
        Absolute path to the saved file, or a string starting with
        "ERROR:" describing what went wrong.
    """
    if msg := _validate_model_id(model_id):
        return f"ERROR: {msg}"
    if not filename or "/" in filename or "\\" in filename or filename in {".", ".."}:
        return f"ERROR: invalid filename {filename!r}"

    target_dir = Path(os.path.expanduser(save_dir)).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / filename

    client = _client(ctx)
    url = f"/model/download/{model_id}"
    try:
        async with client.stream("GET", url, params={"filename": filename}) as resp:
            if "/login/auth" in str(resp.url):
                return f"ERROR: not found (model id {model_id!r} is unknown or private — BioModels redirected to login)"
            if resp.status_code == 404:
                return f"ERROR: file not found (404): {model_id}/{filename}"
            if resp.status_code >= 400:
                body = (await resp.aread()).decode(errors="replace")[:500]
                return f"ERROR: HTTP {resp.status_code} fetching {model_id}/{filename}: {body}"
            with target_path.open("wb") as fh:
                async for chunk in resp.aiter_bytes():
                    fh.write(chunk)
    except httpx.TimeoutException:
        return f"ERROR: download timed out for {model_id}/{filename}"
    except httpx.HTTPError as exc:
        return f"ERROR: HTTP error downloading {model_id}/{filename}: {exc!s}"
    except OSError as exc:
        return f"ERROR: could not write to {target_path}: {exc!s}"

    return str(target_path)


@mcp.tool()
async def get_model_sbml(
    model_id: str,
    ctx: Context,
    max_chars: int = 50_000,
) -> dict:
    """Fetch the latest SBML for a model, with size guarding.

    Looks up the model's main file via `/model/files/{id}` and downloads
    it. If the SBML body exceeds `max_chars`, returns a head/tail
    summary plus an instruction to call `download_model_file` for the
    full content — never dumps a multi-megabyte XML into the chat.

    Args:
        model_id: BioModels accession, e.g. "BIOMD0000000012".
        max_chars: Maximum characters to return inline. Default 50000.

    Returns:
        Dict with `model_id`, `filename`, `mimeType`, `total_chars`,
        `truncated` (bool), and either `sbml` (full text) or
        `sbml_head` + `sbml_tail` + `note` when truncated.
    """
    if msg := _validate_model_id(model_id):
        return _err(msg)
    if max_chars < 1000:
        return _err("max_chars must be >= 1000")

    client = _client(ctx)

    files = await _get_json(
        client, f"/model/files/{model_id}", params={"format": "json"}
    )
    if "error" in files:
        return files
    main = files.get("main") or []
    if not main:
        return _err(f"no main file listed for {model_id}", files=files)
    main_entry = main[0]
    filename = main_entry.get("name")
    if not filename:
        return _err("main file entry missing 'name'", entry=main_entry)

    try:
        resp = await client.get(
            f"/model/download/{model_id}", params={"filename": filename}
        )
    except httpx.TimeoutException:
        return _err("SBML download timed out", model_id=model_id, filename=filename)
    except httpx.HTTPError as exc:
        return _err(f"HTTP error: {exc!s}", model_id=model_id, filename=filename)

    if "/login/auth" in str(resp.url):
        return _err(
            "not found (BioModels redirected to login)",
            model_id=model_id,
            filename=filename,
            status=404,
        )
    if resp.status_code >= 400:
        return _err(
            f"HTTP {resp.status_code}",
            status=resp.status_code,
            url=str(resp.request.url),
            body=resp.text[:500],
        )

    text = resp.text
    total = len(text)
    mime = resp.headers.get("content-type", main_entry.get("mimeType", ""))

    if total <= max_chars:
        return {
            "model_id": model_id,
            "filename": filename,
            "mimeType": mime,
            "total_chars": total,
            "truncated": False,
            "sbml": text,
        }

    head_n = max_chars // 2
    tail_n = max_chars - head_n
    return {
        "model_id": model_id,
        "filename": filename,
        "mimeType": mime,
        "total_chars": total,
        "truncated": True,
        "sbml_head": text[:head_n],
        "sbml_tail": text[-tail_n:],
        "note": (
            f"SBML is {total} chars, exceeding max_chars={max_chars}. "
            f"Showing the first {head_n} and last {tail_n} characters. "
            f"Call download_model_file(model_id={model_id!r}, "
            f"filename={filename!r}) to save the full file locally."
        ),
    }


@mcp.tool()
async def search_parameters(
    query: str,
    ctx: Context,
    num_results: int = 10,
) -> dict:
    """Search reaction parameters and rate laws across BioModels.

    Backed by the BioModels parameter search index (the same one that
    powers the "Parameter Search" tab on biomodels.org). Useful for
    finding kinetic constants (kcat, Km, Vmax, ...) or specific rate-law
    formulas across published models.

    Args:
        query: Search text, e.g. "kcat", "Hill coefficient", "MAPK
            phosphorylation".
        num_results: Max entries to return (1-100). Trimmed client-side
            below the API's minimum page of 10.

    Returns:
        Dict with `entries` (each `{fields: {...}}` containing reaction,
        rate, organism, model, publication, and parameter metadata),
        `recordsTotal`, and `recordsFiltered`.
    """
    if not query or not query.strip():
        return _err("query must be a non-empty string")
    if num_results < 1:
        return _err("num_results must be >= 1")

    api_num = max(num_results, _MIN_API_PAGE)
    data = await _get_json(
        _client(ctx),
        "/parameterSearch/search",
        params={"query": query, "numResults": api_num},
    )
    if "error" in data:
        return data
    entries = data.get("entries", []) or []
    if num_results < len(entries):
        entries = entries[:num_results]
    return {
        "entries": entries,
        "recordsTotal": data.get("recordsTotal"),
        "recordsFiltered": data.get("recordsFiltered"),
    }


def main() -> None:
    """Run the BioModels MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

"""Brain embedding pipeline: chunk text and generate vector embeddings.

Chunks brain page content (compiled_truth + timeline) into ~500-token pieces,
calls Ollama's nomic-embed-text (local, sovereign, 768-dim) by default, and
stores via BrainService.upsert_chunks().

A previous version used OpenAI text-embedding-3-large via OpenAI-compatible API.
That broke in prod because OPENAI_API_KEY started pointing at OpenRouter (which
does not host embedding models), producing a 401 storm. Local Ollama avoids
that class of bug entirely and keeps partner_internal brain pages from leaving
the box. Override path remains for any future cloud swap.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Optional

import asyncpg
import numpy as np

from src.llm_defaults import (
    DEFAULT_BRAIN_QUERY_EXPANSION_MODEL,
    DEFAULT_CHAT_MODEL,
    resolve_chat_endpoint,
    usage_extra_body,
)
from src.services import llm_cache
from src.services.brain_service import (
    PAGE_SCOPE_FILTER,
    BrainPageNotFoundError,
    BrainService,
    ChunkInput,
)

logger = logging.getLogger(__name__)

_MEANING_WAITS_S = 1.5  # for the meaning of a question; it takes 0.2 s when our server is not busy

_auth_failed_at: float = 0.0
_AUTH_BACKOFF_SECONDS = 600
_EXPAND_CACHE: dict[str, tuple[float, list[str]]] = {}
_EXPAND_CACHE_TTL = 300  # 5 minutes
EXPAND_LIMIT_S = 10.0  # Haiku 5.5 rewords in a second or two; a search waits no longer than this for other wordings

# Model config — defaults to local Ollama nomic-embed-text (768-dim, English-strong,
# Apache 2.0). Override via env if you ever need to swap to a cloud provider.
_DEFAULT_PROVIDER = "ollama"  # "ollama" | "openai"
_OLLAMA_DEFAULT_MODEL = "nomic-embed-text"
_OLLAMA_DEFAULT_DIMS = 768
_OPENAI_DEFAULT_MODEL = "text-embedding-3-large"
_OPENAI_DEFAULT_DIMS = 1536
_CHUNK_SIZE = 500  # tokens (~2000 chars)
_CHUNK_OVERLAP = 50  # tokens overlap between chunks


def _resolve_query_expansion_endpoint():
    chat_model = os.environ.get("BRAIN_QUERY_EXPANSION_MODEL", "").strip() or os.environ.get(
        "OPENAI_MODEL", DEFAULT_BRAIN_QUERY_EXPANSION_MODEL
    )
    return resolve_chat_endpoint(
        chat_model or DEFAULT_CHAT_MODEL,
        api_key=os.environ.get("OPENAI_API_KEY"),
        base_url=os.environ.get("OPENAI_BASE_URL"),
        ollama_base_url=os.environ.get("OLLAMA_BASE_URL"),
    )


def _resolve_embed_config() -> dict:
    """Return {provider, base_url, api_key, model, dims} for the embeddings client.

    Provider selection:
      1. BRAIN_EMBEDDINGS_PROVIDER env ("ollama" or "openai") wins if set.
      2. Otherwise default to "ollama" (local nomic-embed-text).

    For Ollama: base_url defaults to http://ollama:11434/api/embeddings (the
    docker-internal hostname). Model + dims default to nomic-embed-text/768.

    For OpenAI: requires BRAIN_EMBEDDINGS_API_KEY (must be a real OpenAI key —
    we deliberately do NOT fall back to OPENAI_API_KEY since that points at
    OpenRouter in prod and OpenRouter has no embeddings endpoint).
    """
    provider = (
        os.environ.get("BRAIN_EMBEDDINGS_PROVIDER", "").strip().lower()
        or _DEFAULT_PROVIDER
    )

    if provider == "openai":
        return {
            "provider": "openai",
            "base_url": (
                os.environ.get("BRAIN_EMBEDDINGS_BASE_URL", "").strip()
                or "https://api.openai.com/v1"
            ),
            "api_key": os.environ.get("BRAIN_EMBEDDINGS_API_KEY", ""),
            "model": (
                os.environ.get("BRAIN_EMBEDDINGS_MODEL", "").strip()
                or _OPENAI_DEFAULT_MODEL
            ),
            "dims": int(
                os.environ.get("BRAIN_EMBEDDINGS_DIMS", "").strip()
                or _OPENAI_DEFAULT_DIMS
            ),
        }

    # Default: local Ollama nomic-embed-text
    base = (
        os.environ.get("BRAIN_EMBEDDINGS_BASE_URL", "").strip()
        or os.environ.get("OLLAMA_BASE_URL", "").strip()
        or "http://ollama:11434"
    )
    # Allow OLLAMA_BASE_URL to come in as either "host:port" or "host:port/v1"
    # (the OpenAI-compat suffix). Strip /v1 — we want the native /api/embeddings
    # endpoint here, which doesn't follow OpenAI's REST shape.
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return {
        "provider": "ollama",
        "base_url": base.rstrip("/"),
        "api_key": "",
        "model": (
            os.environ.get("BRAIN_EMBEDDINGS_MODEL", "").strip()
            or _OLLAMA_DEFAULT_MODEL
        ),
        "dims": int(
            os.environ.get("BRAIN_EMBEDDINGS_DIMS", "").strip()
            or _OLLAMA_DEFAULT_DIMS
        ),
    }


def model_on_our_server() -> Optional[str]:
    """The model that tells the meaning of a text without the text leaving us; None when it is made elsewhere or switched off.
    Ours is an Ollama on this machine, in our own containers (a name without a dot) or in a private network."""
    config = _resolve_embed_config()
    if config["provider"] != "ollama" or _switched_off():
        return None
    host = urllib.parse.urlsplit(config["base_url"]).hostname or ""
    try:
        ours = ipaddress.ip_address(host).is_private
    except ValueError:
        ours = "." not in host or host == "host.docker.internal"
    return config["model"] if ours else None


async def meaning_of(text: str) -> Optional[str]:
    """What a question means, as a database vector; None when our own server is too slow or away: then the words must do. A
    question is never sent out for this."""
    if model_on_our_server() is None:
        return None
    try:
        async with asyncio.timeout(_MEANING_WAITS_S):
            [meaning], _ = await embed_texts([text])
    except (OSError, RuntimeError, ValueError):  # too slow, away, or no numbers in its answer
        logger.warning("A question's meaning could not be made; its words must do", exc_info=True)
        return None
    return as_vector(meaning)


def as_vector(meaning: list[float]) -> str:
    return "[" + ",".join(map(str, meaning)) + "]"


def _switched_off() -> bool:
    return os.environ.get("BRAIN_EMBEDDINGS_DISABLED", "").strip().lower() in ("1", "true", "yes")


def get_embed_dims() -> int:
    """Public accessor for the active embedding dimension. Used by callers who
    need to size pgvector columns or sanity-check vectors before write."""
    return _resolve_embed_config()["dims"]


def _estimate_tokens(text: str) -> int:
    return len(text) // 4


_SENTENCE_RE = re.compile(r'(?<=[.!?])\s+|\n{2,}')


def _split_sentences(text: str) -> list[str]:
    """Split text into sentences on punctuation boundaries or double newlines."""
    parts = _SENTENCE_RE.split(text)
    return [s.strip() for s in parts if s.strip()]


def _bow_vectors(sentences: list[str]) -> np.ndarray:
    """Build bag-of-words matrix for sentences. Cheap local similarity signal."""
    vocab: dict[str, int] = {}
    for s in sentences:
        for w in s.lower().split():
            if w not in vocab:
                vocab[w] = len(vocab)
    if not vocab:
        return np.zeros((len(sentences), 1))
    mat = np.zeros((len(sentences), len(vocab)))
    for i, s in enumerate(sentences):
        counts = Counter(s.lower().split())
        for w, c in counts.items():
            if w in vocab:
                mat[i, vocab[w]] = c
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


def _cosine_similarities(vecs: np.ndarray) -> list[float]:
    """Cosine similarity between adjacent row vectors."""
    sims = []
    for i in range(len(vecs) - 1):
        sims.append(float(np.dot(vecs[i], vecs[i + 1])))
    return sims


def _find_boundaries(sims: list[float]) -> list[int]:
    """Find topic boundaries where similarity drops significantly.

    Uses local minima detection: a boundary exists where similarity drops
    below the mean minus one standard deviation (or at zero-similarity gaps).
    """
    if not sims:
        return []
    arr = np.array(sims)
    mean = float(arr.mean())
    std = float(arr.std())
    threshold = max(mean - std, 0.01)
    boundaries = []
    for i, s in enumerate(sims):
        if s <= threshold:
            boundaries.append(i + 1)
    return boundaries


def chunk_text(text: str, chunk_size: int = _CHUNK_SIZE, overlap: int = _CHUNK_OVERLAP) -> list[str]:
    """Semantic chunking: split on topic boundaries, fall back to size-based split.

    Uses bag-of-words cosine similarity between adjacent sentences to detect
    topic shifts (cheap local approximation of gbrain's Savitzky-Golay approach).
    Merges small segments to respect chunk_size targets.
    """
    if not text or not text.strip():
        return []

    char_size = chunk_size * 4

    if len(text) <= char_size:
        return [text.strip()]

    sentences = _split_sentences(text)

    # Fall back to size-based splitting for very few sentences
    if len(sentences) < 4:
        return _chunk_text_fixed(text, chunk_size, overlap)

    # Compute similarity between adjacent sentences
    vecs = _bow_vectors(sentences)
    sims = _cosine_similarities(vecs)
    boundaries = _find_boundaries(sims)
    if not boundaries:
        return _chunk_text_fixed(text, chunk_size, overlap)

    # Build segments from boundaries
    segments: list[list[str]] = []
    prev = 0
    for b in boundaries:
        if b > prev:
            segments.append(sentences[prev:b])
        prev = b
    if prev < len(sentences):
        segments.append(sentences[prev:])

    # Merge small segments to meet chunk_size target, split large ones
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for seg in segments:
        seg_text = " ".join(seg)
        seg_len = len(seg_text)

        if current_len + seg_len <= char_size:
            current.extend(seg)
            current_len += seg_len + 1
        else:
            if current:
                chunks.append(" ".join(current).strip())
            if seg_len <= char_size:
                current = list(seg)
                current_len = seg_len
            else:
                # Segment too large, split it with the fixed method
                for sub in _chunk_text_fixed(seg_text, chunk_size, overlap):
                    chunks.append(sub)
                current = []
                current_len = 0

    if current:
        chunks.append(" ".join(current).strip())

    return [c for c in chunks if c]


def _chunk_text_fixed(text: str, chunk_size: int = _CHUNK_SIZE, overlap: int = _CHUNK_OVERLAP) -> list[str]:
    """Fixed-size chunking with sentence boundary heuristic (original method)."""
    char_size = chunk_size * 4
    char_overlap = overlap * 4

    if len(text) <= char_size:
        return [text.strip()]

    chunks = []
    start = 0
    while start < len(text):
        end = start + char_size

        if end < len(text):
            search_start = max(start, end - char_size // 5)
            last_period = text.rfind(". ", search_start, end)
            last_newline = text.rfind("\n", search_start, end)
            break_at = max(last_period, last_newline)
            if break_at > search_start:
                end = break_at + 1

        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)

        start = end - char_overlap
        if start >= len(text):
            break

    return chunks


# Ollama's calls run on two threads of their own, never in the event loop's
# shared default pool. On the server's CPU one text of ~1,300 characters takes
# 3-5 s; two at a time was the fastest (8 texts in 17 s, four at a time 34 s,
# measured 2026-12-19). In the shared pool a burst of them (the ~55 tool
# descriptions Sage's tool shortlist embeds after each restart) took every
# thread for minutes, and sign-in checks (asyncio.to_thread) waited behind
# them, so signed-in pages hung.
_OLLAMA_THREADS = 2
_ollama_pool = ThreadPoolExecutor(max_workers=_OLLAMA_THREADS, thread_name_prefix="ollama-embed")


def _ollama_embed_one(base_url: str, model: str, text: str, timeout: int = 60) -> list[float]:
    """Call Ollama /api/embeddings for a single string. Synchronous: Ollama
    serializes inference per model anyway, so async wouldn't buy throughput.
    """
    # Keep the model loaded between calls: after Ollama's default 5 idle
    # minutes it unloads, and reloading took ~60 s locally (measured
    # 2026-10-03), which every Brain search and Sage turn would then wait on.
    keep_alive = os.environ.get("BRAIN_EMBEDDINGS_KEEP_ALIVE", "24h")
    payload = json.dumps({"model": model, "prompt": text, "keep_alive": keep_alive}).encode()
    req = urllib.request.Request(
        f"{base_url}/api/embeddings",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read())
    emb = body.get("embedding")
    if not isinstance(emb, list) or not emb:
        raise RuntimeError(f"Ollama returned no embedding (model={model}, body keys={list(body.keys())})")
    return [float(x) for x in emb]


async def embed_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    """Embeddings for a batch of texts with the configured provider.

    The public entry point for other modules (e.g. the Sage tool shortlist).
    Returns (embeddings, resolved_model_name); raises RuntimeError when
    embeddings are disabled or the provider fails.
    """
    return await _get_embeddings(texts)


async def _get_embeddings(texts: list[str]) -> tuple[list[list[float]], str]:
    """Generate embeddings for a batch of texts.

    Default provider is local Ollama (nomic-embed-text, 768-dim). Override to
    OpenAI by setting BRAIN_EMBEDDINGS_PROVIDER=openai +
    BRAIN_EMBEDDINGS_API_KEY=<real-OpenAI-key>.

    Returns (embeddings, resolved_model_name).
    """
    global _auth_failed_at

    # Hard-disable flag: short-circuits all provider calls. Set this if you
    # ever need to silence the embedding path (e.g. provider outage, debugging).
    if _switched_off():
        raise RuntimeError("Embeddings disabled via BRAIN_EMBEDDINGS_DISABLED env")

    if _auth_failed_at and (time.monotonic() - _auth_failed_at) < _AUTH_BACKOFF_SECONDS:
        raise RuntimeError(
            "Embeddings disabled: auth failed recently, retrying in %ds"
            % int(_AUTH_BACKOFF_SECONDS - (time.monotonic() - _auth_failed_at))
        )

    cfg = _resolve_embed_config()

    if cfg["provider"] == "ollama":
        # Ollama's /api/embeddings is one text per call, run on Ollama's own
        # threads (_ollama_pool) so the event loop never waits on it. When one
        # call fails, or the caller stops waiting, the calls not yet started
        # are dropped: they would only keep Ollama busy for nothing.
        loop = asyncio.get_running_loop()
        calls = [
            loop.run_in_executor(_ollama_pool, _ollama_embed_one, cfg["base_url"], cfg["model"], t)
            for t in texts
        ]
        try:
            embeddings = await asyncio.gather(*calls)
        except BaseException:
            for call in calls:
                call.cancel()
            raise

        # Sanity-check the dim — if Ollama is serving a different model than
        # we expect, fail loud rather than silently writing wrong-dim vectors
        # into pgvector (where a dim mismatch would error on insert anyway).
        if embeddings and len(embeddings[0]) != cfg["dims"]:
            raise RuntimeError(
                f"Ollama embedding dim mismatch: expected {cfg['dims']}, got {len(embeddings[0])} "
                f"(model={cfg['model']}, base_url={cfg['base_url']})"
            )
        return list(embeddings), cfg["model"]

    # OpenAI provider path (kept for the eventual cloud-tier swap)
    from openai import AsyncOpenAI, AuthenticationError

    if not cfg["api_key"]:
        raise RuntimeError(
            "OpenAI embeddings selected but BRAIN_EMBEDDINGS_API_KEY is empty. "
            "Set a real OpenAI key, or remove BRAIN_EMBEDDINGS_PROVIDER to fall "
            "back to the local Ollama default."
        )

    client = AsyncOpenAI(api_key=cfg["api_key"], base_url=cfg["base_url"])
    try:
        response = await client.embeddings.create(
            model=cfg["model"], input=texts, dimensions=cfg["dims"],
        )
    except AuthenticationError:
        _auth_failed_at = time.monotonic()
        logger.error(
            "Embeddings auth failed against %s, disabling for %ds.",
            cfg["base_url"], _AUTH_BACKOFF_SECONDS,
        )
        raise

    return [item.embedding for item in response.data], cfg["model"]


async def expand_query(query: str, n_variants: int = 3) -> list[str]:
    """Generate search query variants via LLM for multi-query expansion.

    Returns the original query plus up to n_variants rewrites.
    Falls back to [query] on any failure (LLM down, bad key, no answer in EXPAND_LIMIT_S).
    Results cached for 5 minutes to avoid repeat LLM calls for identical queries.
    """
    global _auth_failed_at

    cache_key = query.strip().lower()
    cached = _EXPAND_CACHE.get(cache_key)
    if cached:
        ts, variants = cached
        if (time.monotonic() - ts) < _EXPAND_CACHE_TTL:
            return variants

    from openai import AsyncOpenAI, AuthenticationError

    if _auth_failed_at and (time.monotonic() - _auth_failed_at) < _AUTH_BACKOFF_SECONDS:
        return [query]

    # expand_query is a CHAT call, not an embedding call. It follows the same
    # Gemma brain profile as Sage, while embeddings remain independent.
    endpoint = _resolve_query_expansion_endpoint()
    if not endpoint.api_key:
        return [query]

    client = AsyncOpenAI(api_key=endpoint.api_key, base_url=endpoint.base_url)
    system = (
        # What the notes are about: without it "stand count" was reworded for drilling rigs, "last flight" for airlines.
        f"Generate {n_variants} alternative search queries for a knowledge base of notes about farms (fields, plots, "
        "crops, soil, weather, drone and satellite photos), telecom towers (sites, antennas, dishes), and the people "
        "and companies who work with them. Each should capture a different angle or phrasing of the same intent. "
        "Return ONLY the queries, one per line, no numbering or bullets."
    )

    async def expand() -> dict:
        resp = await client.chat.completions.create(
            model=endpoint.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": query}],
            # No temperature: Claude refuses one from Haiku 5.5 on (HTTP 400). Thinking counts toward the tokens:
            # three short lines took Haiku 5.5 between 34 and 242 (2026-12-22).
            max_tokens=1000,
            extra_body=usage_extra_body(client.base_url),
        )
        llm_cache.record("brain_query_expansion", resp.usage, endpoint.model)
        return {"text": llm_cache.finished_text(resp)}

    try:
        # The same query asked again, in any chat or after a restart, costs nothing.
        async with asyncio.timeout(EXPAND_LIMIT_S):
            expanded, _ = await llm_cache.answer("brain_query_expansion",
                                                 llm_cache.key_of(endpoint.model, system, query), expand)
    except AuthenticationError:
        _auth_failed_at = time.monotonic()
        return [query]
    except Exception:
        logger.warning("A Brain search was not reworded; it runs as typed", exc_info=True)
        return [query]

    raw = expanded["text"].strip()
    variants = [line.strip() for line in raw.splitlines() if line.strip()]
    result = [query] + variants[:n_variants]
    _EXPAND_CACHE[cache_key] = (time.monotonic(), result)
    if len(_EXPAND_CACHE) > 256:
        oldest = min(_EXPAND_CACHE, key=lambda k: _EXPAND_CACHE[k][0])
        del _EXPAND_CACHE[oldest]
    return result


async def embed_page(
    conn: asyncpg.Connection,
    brain: BrainService,
    slug: str,
) -> int:
    """Chunk and embed a single brain page. Returns number of chunks created."""
    page = await brain.get_page(conn, slug)
    if not page:
        logger.warning("embed_page: page '%s' not found", slug)
        return 0

    # Build text to embed: compiled_truth + timeline
    parts = []
    if page.compiled_truth:
        parts.append(page.compiled_truth)
    if page.timeline:
        parts.append(page.timeline)

    # Also pull timeline entries
    timeline_entries = await brain.get_timeline(conn, slug, limit=50)
    for entry in timeline_entries:
        parts.append(f"{entry['date']}: {entry['summary']}")

    full_text = "\n\n".join(parts)
    if not full_text.strip():
        return 0

    chunks = chunk_text(full_text)
    if not chunks:
        return 0

    # Get embeddings in one batch
    embeddings, resolved_model = await _get_embeddings(chunks)

    # Build ChunkInput list
    chunk_inputs = []
    for i, (text, embedding) in enumerate(zip(chunks, embeddings)):
        chunk_inputs.append(
            ChunkInput(
                chunk_index=i,
                chunk_text=text,
                chunk_source="compiled_truth",
                embedding=embedding,
                model=resolved_model,
                token_count=_estimate_tokens(text),
            )
        )

    try:
        await brain.upsert_chunks(conn, slug, chunk_inputs)
    except BrainPageNotFoundError:
        logger.info("Embedding result discarded because page '%s' was deleted", slug)
        return 0
    logger.info("Embedded page '%s': %d chunks", slug, len(chunk_inputs))
    return len(chunk_inputs)


async def embed_all_stale(
    conn: asyncpg.Connection,
    brain: BrainService,
    limit: int = 50,
) -> dict:
    """Find pages with content but no embeddings, and embed them.

    Returns: {embedded: int, skipped: int, errors: int}
    """
    if _switched_off():
        return {"embedded": 0, "skipped": 0, "errors": 0, "disabled_by_env": True}
    if _auth_failed_at and (time.monotonic() - _auth_failed_at) < _AUTH_BACKOFF_SECONDS:
        return {"embedded": 0, "skipped": 0, "errors": 0, "auth_disabled": True}

    # Find pages that have content but no chunks with embeddings.
    # Use brain_service.get_page's scope filter so this SELECT only
    # returns rows the same connection can actually resolve. Without this,
    # partner_internal pages slip through to embed_page() where get_page
    # filters them out and we log "page not found" forever (the rows never
    # get embeddings, so the next tick finds them again — infinite WARN
    # loop). The maintenance + hook-processor connections run with empty
    # app.partner_id, so this excludes partner_internal rows from them and
    # leaves those rows for embedding inside the partner's own session.
    # Force a hash anti-join. Under the Brain RLS policies (app role) the
    # planner otherwise walks pages newest-first in a nested loop, expecting
    # LIMIT to stop it early; with nothing stale it compares every page with
    # every chunk (ran 33+ min on 431k pages, 2026-10-03). Hash: ~5 s.
    async with conn.transaction():
        await conn.execute("SET LOCAL enable_nestloop = off")
        rows = await conn.fetch(
            f"""
            SELECT p.slug FROM brain_pages p
            WHERE (p.compiled_truth != '' OR p.timeline != '')
              {PAGE_SCOPE_FILTER.format(a="p.")}
              AND NOT EXISTS (
                  SELECT 1 FROM brain_content_chunks cc
                  WHERE cc.page_id = p.id AND cc.embedded_at IS NOT NULL
              )
            ORDER BY p.updated_at DESC
            LIMIT $1
            """,
            limit,
        )

    embedded = 0
    skipped = 0
    errors = 0

    for row in rows:
        if _auth_failed_at and (time.monotonic() - _auth_failed_at) < _AUTH_BACKOFF_SECONDS:
            break
        try:
            n = await embed_page(conn, brain, row["slug"])
            if n > 0:
                embedded += 1
            else:
                skipped += 1
        except Exception:
            logger.exception("Failed to embed page '%s'", row["slug"])
            errors += 1

    return {"embedded": embedded, "skipped": skipped, "errors": errors}


# Newest brain_pages.updated_at a completed stale-embedding scan has covered
# (per process). The scan reads every page (6.7 s on 432k pages, measured
# 2026-10-03) and almost always finds nothing, so callers that tick often
# use embed_stale_if_pages_changed; max(updated_at) is an index lookup.
_stale_scan_covered_through: datetime | None = None


async def embed_stale_if_pages_changed(
    conn: asyncpg.Connection,
    brain: BrainService,
    *,
    limit: int,
    hooks_processed: int = 0,
) -> dict:
    """embed_all_stale, but only when a Brain page changed since the last
    scan that caught up (or ``hooks_processed`` says this tick wrote pages)."""
    global _stale_scan_covered_through
    # Read before scanning: a page written during the scan is newer than
    # this mark, so the next tick still scans.
    latest = await conn.fetchval("SELECT max(updated_at) FROM brain_pages")
    unchanged = (
        not hooks_processed
        and _stale_scan_covered_through is not None
        and (latest is None or latest <= _stale_scan_covered_through)
    )
    if unchanged:
        return {"embedded": 0, "skipped": 0, "errors": 0, "unchanged": True}
    result = await embed_all_stale(conn, brain, limit=limit)
    found = result.get("embedded", 0) + result.get("skipped", 0) + max(result.get("errors", 0), 0)
    # A full batch may leave more stale pages; keep scanning until one is short.
    if found < limit:
        _stale_scan_covered_through = latest
    return result

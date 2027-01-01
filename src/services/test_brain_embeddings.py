import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from src._test_anthropic_api import BASE_URL, HAIKU, AnthropicApi
from src.services import brain_embeddings
from src.services.brain_service import BrainPageNotFoundError


class _DeletedPageBrain:
    async def get_page(self, conn, slug):
        return SimpleNamespace(compiled_truth="A field observation", timeline="")

    async def get_timeline(self, conn, slug, limit):
        return []

    async def upsert_chunks(self, conn, slug, chunks):
        raise BrainPageNotFoundError(f"Page not found: {slug}")


@pytest.mark.asyncio
async def test_embed_page_discards_result_when_page_was_deleted(monkeypatch):
    async def fake_embeddings(chunks):
        return [[0.1, 0.2] for _ in chunks], "test-model"

    monkeypatch.setattr(brain_embeddings, "_get_embeddings", fake_embeddings)

    count = await brain_embeddings.embed_page(
        object(), _DeletedPageBrain(), "deleted-during-embedding"
    )

    assert count == 0


@pytest.mark.asyncio
async def test_embed_page_does_not_hide_unrelated_value_errors(monkeypatch):
    async def fake_embeddings(chunks):
        return [[0.1, 0.2] for _ in chunks], "test-model"

    class BrokenBrain(_DeletedPageBrain):
        async def upsert_chunks(self, conn, slug, chunks):
            raise ValueError("invalid embedding dimensions")

    monkeypatch.setattr(brain_embeddings, "_get_embeddings", fake_embeddings)

    with pytest.raises(ValueError, match="invalid embedding dimensions"):
        await brain_embeddings.embed_page(object(), BrokenBrain(), "still-present")


def _ollama_answers_with(monkeypatch, call):
    """Embeddings from Ollama, with `call` standing in for one HTTP call to it."""
    monkeypatch.delenv("BRAIN_EMBEDDINGS_DISABLED", raising=False)
    monkeypatch.setattr(brain_embeddings, "_auth_failed_at", 0.0)
    monkeypatch.setattr(brain_embeddings, "_resolve_embed_config", lambda: {
        "provider": "ollama", "base_url": "http://ollama.test", "api_key": None, "model": "fake-embed", "dims": 2})
    monkeypatch.setattr(brain_embeddings, "_ollama_embed_one", call)


@pytest.mark.asyncio
async def test_ollama_calls_leave_the_shared_threads_to_sign_in_checks(monkeypatch):
    """2026-12-19: Sage's ~55 tool descriptions sent at once took every thread of the
    shared pool for minutes; sign-in checks (asyncio.to_thread) waited behind them
    and signed-in pages hung. Ollama's calls now run on two threads of their own."""
    release = threading.Event()
    lock = threading.Lock()
    running, most, threads = 0, 0, set()

    def slow_call(base_url, model, text, timeout=60):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
            threads.add(threading.current_thread().name)
        release.wait(10)  # Ollama busy with each text for seconds
        with lock:
            running -= 1
        return [1.0, float(len(text))]

    _ollama_answers_with(monkeypatch, slow_call)
    texts = [f"tool description {i}" for i in range(40)]  # more than the shared pool's 32 threads at most
    batch = asyncio.create_task(brain_embeddings.embed_texts(texts))
    try:
        for _ in range(500):  # until both of Ollama's threads are taken (5 s at most)
            if running >= 2:
                break
            await asyncio.sleep(0.01)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "signed in"), 2.0) == "signed in"
    finally:
        release.set()
    vectors, model = await asyncio.wait_for(batch, 10)
    assert model == "fake-embed"
    assert vectors == [[1.0, float(len(t))] for t in texts]  # in the order asked
    assert most == brain_embeddings._OLLAMA_THREADS
    assert threads and all(name.startswith("ollama-embed") for name in threads)


@pytest.mark.asyncio
async def test_a_failed_ollama_call_drops_the_calls_not_yet_started(monkeypatch):
    started: list[str] = []
    lock = threading.Lock()

    def call(base_url, model, text, timeout=60):
        with lock:
            started.append(text)
        if text == "text 0":
            raise TimeoutError("Ollama took over 60 s")
        time.sleep(0.05)
        return [1.0, 0.0]

    _ollama_answers_with(monkeypatch, call)
    with pytest.raises(TimeoutError):
        await brain_embeddings.embed_texts([f"text {i}" for i in range(30)])
    await asyncio.sleep(0.3)  # the calls already running finish
    assert len(started) < 10  # the other 20-odd never reached Ollama


@pytest.mark.asyncio
async def test_a_caller_that_stops_waiting_leaves_two_calls_running_and_starts_no_more(monkeypatch):
    """Sage's tool ranking waits 1 s for its query embedding (sage_tool_shortlist.QUERY_EMBED_TIMEOUT_S).
    When it stops waiting, at most Ollama's two threads are still busy, and nothing queued starts after."""
    release = threading.Event()
    lock = threading.Lock()
    started: list[str] = []

    def call(base_url, model, text, timeout=60):
        with lock:
            started.append(text)
        release.wait(10)  # Ollama busy with each text for seconds
        return [1.0, 0.0]

    _ollama_answers_with(monkeypatch, call)
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(brain_embeddings.embed_texts([f"text {i}" for i in range(30)]), 0.2)
        with lock:
            running = len(started)
    finally:
        release.set()
    await asyncio.sleep(0.3)  # a queued call, were any left, would start now that the running ones end
    assert 0 < running <= 2  # Ollama's two threads at most (the whole shared pool before)
    assert len(started) == running


def _claude_rewords(monkeypatch, api):
    """The rewording of searches wired to `api`, with nothing kept; returns the warnings it logs."""
    async def nothing_kept(kind, key, compute):
        return await compute(), False

    warnings: list[str] = []
    monkeypatch.setenv("BRAIN_QUERY_EXPANSION_MODEL", HAIKU)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_BASE_URL", BASE_URL)
    monkeypatch.setattr(brain_embeddings, "AsyncOpenAI", api.client)
    monkeypatch.setattr(brain_embeddings.llm_cache, "answer", nothing_kept)
    monkeypatch.setattr(brain_embeddings, "_EXPAND_CACHE", {})
    monkeypatch.setattr(brain_embeddings, "_auth_failed_at", 0.0)
    monkeypatch.setattr(brain_embeddings.logger, "warning", lambda message, *args, **_: warnings.append(message))
    return warnings


@pytest.mark.asyncio
async def test_claude_rewords_a_search(monkeypatch):
    api = AnthropicApi("maize stand gaps\ndrought and missing maize\npoor emergence after dry weather")
    warnings = _claude_rewords(monkeypatch, api)
    assert await brain_embeddings.expand_query("maize gaps after dry spell") == [
        "maize gaps after dry spell", "maize stand gaps", "drought and missing maize", "poor emergence after dry weather"]
    assert warnings == [] and len(api.sent) == 1
    said = api.sent[0]["messages"][0]["content"]
    assert "farms" in said and "telecom towers" in said  # or "stand count" is reworded for drilling rigs


@pytest.mark.asyncio
async def test_a_search_goes_on_as_typed_when_the_rewording_fails_and_the_log_says_so(monkeypatch):
    # The refusal of every rewording since 2026-10-10 was logged at debug level only, so nobody saw it.
    api = AnthropicApi("maize stand", "length")
    warnings = _claude_rewords(monkeypatch, api)
    assert await brain_embeddings.expand_query("maize gaps") == ["maize gaps"]
    assert len(warnings) == 1
    api.text, api.finish_reason = "maize stand gaps", "stop"  # the failure is not remembered: the next search is reworded
    assert await brain_embeddings.expand_query("maize gaps") == ["maize gaps", "maize stand gaps"]


@pytest.mark.asyncio
async def test_a_search_does_not_wait_long_for_its_other_wordings(monkeypatch):
    async def late(kind, key, compute):
        await asyncio.sleep(1)
        return {"text": "maize stand gaps"}, False

    warnings = _claude_rewords(monkeypatch, AnthropicApi())
    monkeypatch.setattr(brain_embeddings.llm_cache, "answer", late)
    monkeypatch.setattr(brain_embeddings, "EXPAND_LIMIT_S", 0.05)
    assert await brain_embeddings.expand_query("maize gaps") == ["maize gaps"] and len(warnings) == 1

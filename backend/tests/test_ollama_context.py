"""Prompts that outgrow Ollama's context must never be cut silently."""
from __future__ import annotations

import json

import httpx
import pytest

from verdikt.core.models import Chunk, Domain, Project, Rating, RatingDimension
from verdikt.inference import ollama
from verdikt.inference.crystalliser import ProfileCrystalliser
from verdikt.inference.dimension_discoverer import DimensionDiscoverer
from verdikt.inference.resolver import LLMTarget

TARGET = LLMTarget(provider="ollama", base_url="http://ollama", model="m")


class FakeOllama:
    """Counts 4 bytes per token and refuses oversized prompts, as Ollama does with truncate=false."""

    def __init__(self, model_limit: int = 131072) -> None:
        self.model_limit = model_limit
        self.requests: list[dict] = []
        self.accepted: list[dict] = []

    def post(self, url, json, **kwargs):
        self.requests.append(json)
        self.timeout = kwargs["timeout"]
        assert json["truncate"] is False
        tokens = len(json["prompt"].encode()) // 4
        context = min(json["options"]["num_ctx"], self.model_limit)
        request = httpx.Request("POST", url)
        if tokens >= context:
            message = f"request ({tokens} tokens) exceeds the available context size ({context} tokens), try increasing it"
            return httpx.Response(400, json={"error": message}, request=request)
        self.accepted.append(json)
        return httpx.Response(200, json={"response": '{"summary": "S", "proposed_dimensions": []}', "prompt_eval_count": tokens}, request=request)


@pytest.fixture
def server(monkeypatch):
    fake = FakeOllama()
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


def _build(words: int, dims=("Prose",), **kwargs):
    project = Project(name="T", domain=Domain.TEXT, rating_dimensions=[RatingDimension(name=d, description="d") for d in dims])
    chunks = {
        f"c{i}": Chunk(id=f"c{i}", project_id="p", material_item_id="m", content=f"MARK{i}. " + "passage " * words, position=i, size=words)
        for i in range(10)
    }
    ratings = [
        Rating(project_id="p", chunk_id=f"c{i}", material_item_id="m", dimension_scores={d: 1 + i * 0.4 for d in dims})
        for i in range(10)
    ]
    crystalliser = ProfileCrystalliser(TARGET, **kwargs)
    profile, _, _ = crystalliser.crystallise(project, ratings, chunks)
    return crystalliser, profile


def _marks(request: dict) -> set[int]:
    return {i for i in range(10) if f"MARK{i}." in request["prompt"]}


def test_full_size_profile_prompt_gets_enough_context(server):
    crystalliser, profile = _build(words=700)
    assert _marks(server.accepted[0]) == set(range(10))
    assert server.requests == server.accepted
    assert server.accepted[0]["options"]["num_ctx"] > 4096
    assert crystalliser.warnings == []
    assert profile.dimensions[0].summary == "S"
    assert server.timeout == 900


def test_short_prompt_requests_a_small_context(server):
    _build(words=10)
    assert {r["options"]["num_ctx"] for r in server.requests} == {4096}


def test_context_never_shrinks_during_a_run(server):
    # Every change makes Ollama reload the model
    _build(words=700, dims=("Prose", "Pacing"))
    assert len({r["options"]["num_ctx"] for r in server.requests}) == 1


def test_uses_fewer_examples_and_says_so(server):
    crystalliser, _ = _build(words=700, max_context=8192)
    assert _marks(server.accepted[0]) == {0, 1, 8, 9}
    assert len(crystalliser.warnings) == 1
    assert crystalliser.warnings[0].startswith("Prose: only the 2 highest- and 2 lowest-rated examples")
    assert {r["options"]["num_ctx"] for r in server.requests} == {8192}


def test_model_with_a_shorter_context_than_configured(server):
    server.model_limit = 8192
    crystalliser, _ = _build(words=700)
    assert len(_marks(server.accepted[0])) == 4
    assert crystalliser.warnings


def test_nothing_fits_raises_a_clear_error(server):
    with pytest.raises(ollama.ContextOverflowError, match="OLLAMA_MAX_CONTEXT"):
        _build(words=20000, max_context=4096)


def test_low_estimate_is_retried_at_the_maximum(server, monkeypatch):
    monkeypatch.setattr(ollama, "context_for", lambda *_: 4096)
    crystalliser, _ = _build(words=700)
    assert [r["options"]["num_ctx"] for r in server.requests] == [4096, 16384, 16384]
    assert crystalliser.warnings == []


def test_other_errors_are_not_treated_as_overflow(monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs)
        return httpx.Response(400, json={"error": "some other problem"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(httpx.HTTPStatusError):
        ollama.generate(TARGET, "x", max_context=16384, timeout=1)
    assert len(calls) == 1


def test_single_image_refusal_is_explained(monkeypatch):
    message = "this model only supports one image while more than one image requested"
    monkeypatch.setattr(httpx, "post", lambda url, **_: httpx.Response(400, json={"error": message}, request=httpx.Request("POST", url)))
    with pytest.raises(RuntimeError, match="'m' accepts only one image per request.*Choose another"):
        ollama.generate(TARGET, "x", ["aW1n", "aW1n"], max_context=16384, timeout=1)


def test_timeout_names_the_cause(monkeypatch):
    def post(*_args, **_kwargs):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(RuntimeError, match="did not answer within 900 seconds"):
        ollama.generate(TARGET, "x", max_context=16384, timeout=900)


@pytest.mark.parametrize("message", [
    "request (12000 tokens) exceeds the available context size (4096 tokens), try increasing it",
    "the prompt is longer than the context length currently available to the model; shorten the prompt",
    "the input length exceeds the context length",
])
def test_overflow_messages_are_recognised(message):
    assert ollama._is_overflow(httpx.Response(400, text=json.dumps({"error": message})))


def test_discovery_synthesis_of_many_ratings_is_not_cut(server):
    project = Project(name="T", domain=Domain.TEXT, rating_dimensions=[])
    descriptions = [(2.0 if i % 2 else -2.0, f"MARK{i}. " + "quality " * 50) for i in range(100)]
    DimensionDiscoverer(TARGET)._extract_dimensions(descriptions, project)
    request = server.accepted[0]
    assert request["options"]["num_ctx"] > 4096
    assert all(f"MARK{i}." in request["prompt"] for i in range(100))


def test_discovery_overflow_keeps_its_message(server):
    project = Project(name="T", domain=Domain.TEXT, rating_dimensions=[])
    with pytest.raises(ollama.ContextOverflowError):
        DimensionDiscoverer(TARGET, max_context=4096)._extract_dimensions([(2.0, "quality " * 9000)], project)

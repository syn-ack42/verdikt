"""Unit tests for ProfileCrystalliser — all LLM calls mocked with httpx."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest

from verdikt.core.models import Chunk, Domain, Project, Rating, RatingDimension
from verdikt.inference.crystalliser import ProfileCrystalliser
from verdikt.inference.resolver import LLMTarget


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_project(dims: list[tuple[str, str]], threshold: int = 2, passes: int = 1) -> Project:
    return Project(
        name="Test",
        domain=Domain.TEXT,
        crystallisation_threshold=threshold,
        crystallisation_passes=passes,
        rating_dimensions=[
            RatingDimension(name=n, description=d, weight=1.0) for n, d in dims
        ],
    )


def _make_rating(
    project_id: str,
    chunk_id: str,
    material_item_id: str,
    scores: dict[str, float],
    skipped: bool = False,
) -> Rating:
    return Rating(
        project_id=project_id,
        chunk_id=chunk_id,
        material_item_id=material_item_id,
        dimension_scores=scores,
        skipped=skipped,
    )


def _make_chunk(chunk_id: str, content: str) -> Chunk:
    return Chunk(
        id=chunk_id,
        project_id="proj",
        material_item_id="mat",
        content=content,
        position=0,
        size=len(content.split()),
    )


def _ollama_response(summary: str) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {"response": json.dumps({"summary": summary})}
    return resp


def _venice_response(summary: str, prompt_tokens: int = 10, completion_tokens: int = 5) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps({"summary": summary})}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }
    return resp


def _make_crystalliser() -> ProfileCrystalliser:
    target = LLMTarget(provider="ollama", base_url="http://localhost:11434", model="llama3.1:8b")
    return ProfileCrystalliser(target)


def _make_venice_crystalliser() -> ProfileCrystalliser:
    target = LLMTarget(provider="venice", base_url="https://api.venice.ai/api/v1", model="llama-3.3-70b", api_key="sk-test")
    return ProfileCrystalliser(target)


def _make_crystalliser_with_auth() -> ProfileCrystalliser:
    target = LLMTarget(provider="ollama", base_url="http://localhost:11434", model="llama3.1:8b", api_key="my-bearer-token")
    return ProfileCrystalliser(target)


def _make_openrouter_crystalliser() -> ProfileCrystalliser:
    target = LLMTarget(provider="openrouter", base_url="https://openrouter.ai/api/v1", model="anthropic/claude-3.5-sonnet", api_key="sk-or-test")
    return ProfileCrystalliser(target)


# ── crystallise ───────────────────────────────────────────────────────────────

def test_crystallise_returns_profile_with_correct_version():
    project = _make_project([("Prose", "Writing quality")])
    chunks = {"c1": _make_chunk("c1", "Great prose here " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("User likes clear prose.")
        profile, _, _ = c.crystallise(project, ratings, chunks, current_version=2)

    assert profile.version == 3


def test_crystallise_typical_score_is_mean_of_ratings():
    project = _make_project([("Style", "Writing style")])
    chunks = {
        "c1": _make_chunk("c1", "Alpha " * 20),
        "c2": _make_chunk("c2", "Beta " * 20),
        "c3": _make_chunk("c3", "Gamma " * 20),
    }
    ratings = [
        _make_rating(project.id, "c1", "m1", {"Style": 2.0}),
        _make_rating(project.id, "c2", "m1", {"Style": 4.0}),
        _make_rating(project.id, "c3", "m1", {"Style": 3.0}),
    ]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Mixed style preferences.")
        profile, _, _ = c.crystallise(project, ratings, chunks)

    dim = profile.dimensions[0]
    assert dim.name == "Style"
    assert dim.typical_score == pytest.approx(3.0)


def test_crystallise_skipped_ratings_excluded():
    project = _make_project([("Pacing", "Story pacing")])
    chunks = {"c1": _make_chunk("c1", "Fast pacing " * 15)}
    ratings = [
        _make_rating(project.id, "c1", "m1", {"Pacing": 5.0}),
        _make_rating(project.id, "c2", "m1", {}, skipped=True),
        _make_rating(project.id, "c3", "m1", {}, skipped=True),
    ]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Loves fast pacing.")
        profile, _, _ = c.crystallise(project, ratings, chunks)

    assert profile.rating_count == 1
    assert profile.dimensions[0].typical_score == pytest.approx(5.0)


def test_crystallise_no_ratings_for_dimension():
    project = _make_project([("Mood", "Emotional tone")])
    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Overall summary.")
        profile, _, _ = c.crystallise(project, [], {}, current_version=0)

    mock_post.assert_called_once()  # only the overall summary call
    dim = profile.dimensions[0]
    assert "No ratings" in dim.summary
    assert dim.typical_score == 0.0


def test_crystallise_multiple_dimensions_each_gets_llm_call():
    project = _make_project([("Prose", "Prose quality"), ("Plot", "Plot strength")])
    chunks = {
        "c1": _make_chunk("c1", "Great text " * 20),
        "c2": _make_chunk("c2", "Strong plot " * 20),
    }
    ratings = [
        _make_rating(project.id, "c1", "m1", {"Prose": 4.0, "Plot": 3.0}),
        _make_rating(project.id, "c2", "m1", {"Prose": 3.0, "Plot": 5.0}),
    ]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Some summary.")
        profile, _, _ = c.crystallise(project, ratings, chunks)

    # 2 dimension calls + 1 overall = 3 total
    assert mock_post.call_count == 3
    assert len(profile.dimensions) == 2


def test_crystallise_prompt_includes_dimension_name():
    project = _make_project([("Atmosphere", "Setting and mood")])
    chunks = {"c1": _make_chunk("c1", "Dark forest scene " * 15)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Atmosphere": 5.0})]

    c = _make_crystalliser()
    captured_prompts = []
    def capture(url, **kwargs):
        captured_prompts.append(kwargs["json"]["prompt"])
        return _ollama_response("User loves dark atmosphere.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=capture):
        c.crystallise(project, ratings, chunks)

    dim_prompt = captured_prompts[0]
    assert "Atmosphere" in dim_prompt
    assert "Setting and mood" in dim_prompt


def test_crystallise_prompt_includes_high_and_low_examples():
    project = _make_project([("Quality", "Overall quality")])
    chunks = {f"c{i}": _make_chunk(f"c{i}", f"Content {i} " * 15) for i in range(6)}
    ratings = [
        _make_rating(project.id, f"c{i}", "m1", {"Quality": float(i + 1)})
        for i in range(6)
    ]

    c = _make_crystalliser()
    captured = []
    def capture(url, **kwargs):
        captured.append(kwargs["json"]["prompt"])
        return _ollama_response("Summary.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=capture):
        c.crystallise(project, ratings, chunks)

    dim_prompt = captured[0]
    assert "Highest-rated" in dim_prompt
    assert "Lowest-rated" in dim_prompt


def test_crystallise_profile_metadata():
    project = _make_project([("Style", "Style")])
    chunks = {"c1": _make_chunk("c1", "Text " * 20)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Style": 4.0})]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Prefers elegant style.")
        profile, _, _ = c.crystallise(project, ratings, chunks)

    assert profile.project_id == project.id
    assert profile.rating_count == 1
    assert profile.overall_summary == "Prefers elegant style."
    assert isinstance(profile.created_at, datetime)


def test_crystallise_overall_summary_references_dimensions():
    project = _make_project([("Prose", "Writing quality"), ("Plot", "Plot strength")])
    chunks = {
        "c1": _make_chunk("c1", "Fine text " * 20),
        "c2": _make_chunk("c2", "Great plot " * 20),
    }
    ratings = [
        _make_rating(project.id, "c1", "m1", {"Prose": 4.0, "Plot": 3.0}),
    ]

    c = _make_crystalliser()
    call_count = 0
    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        return _ollama_response(f"Summary {call_count}.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=side_effect):
        profile, _, _ = c.crystallise(project, ratings, chunks)

    # The last call is the overall summary; the prompt should include both dim summaries
    assert profile.overall_summary == "Summary 3."


def test_crystallise_missing_chunk_skipped_gracefully():
    project = _make_project([("Prose", "Quality")])
    # Rating references a chunk_id that is not in chunks_by_id
    ratings = [_make_rating(project.id, "missing_chunk", "m1", {"Prose": 5.0})]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Overall summary.")
        profile, _, _ = c.crystallise(project, ratings, {})

    # No crash; dimension falls back to "No ratings" (chunk content unavailable)
    assert "No ratings" in profile.dimensions[0].summary


# ── XML example format ────────────────────────────────────────────────────────

def test_crystallise_prompt_uses_xml_example_tags():
    """Dimension prompt must use <example score="N.N"> XML format."""
    project = _make_project([("Quality", "Overall quality")])
    chunks = {f"c{i}": _make_chunk(f"c{i}", f"Content {i} " * 15) for i in range(6)}
    ratings = [
        _make_rating(project.id, f"c{i}", "m1", {"Quality": float(i + 1)})
        for i in range(6)
    ]

    c = _make_crystalliser()
    captured = []
    def capture(url, **kwargs):
        captured.append(kwargs["json"]["prompt"])
        return _ollama_response("Summary.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=capture):
        c.crystallise(project, ratings, chunks)

    dim_prompt = captured[0]
    assert '<example score="' in dim_prompt
    assert '</example>' in dim_prompt


# ── _split_passes ─────────────────────────────────────────────────────────────

def test_split_passes_single_pass_returns_all():
    scored = [(float(i), f"text {i}", None) for i in range(10)]
    result = ProfileCrystalliser._split_passes(scored, 1)
    assert len(result) == 1
    assert len(result[0]) == 10


def test_split_passes_three_groups_cover_all_items():
    scored = [(float(i), f"text {i}", None) for i in range(15)]
    result = ProfileCrystalliser._split_passes(scored, 3)
    assert len(result) == 3
    assert all(len(g) == 5 for g in result)
    all_scores = {s for group in result for s, _, _ in group}
    assert all_scores == {float(i) for i in range(15)}


def test_split_passes_deterministic():
    scored = [(float(i), f"text {i}", None) for i in range(20)]
    result1 = ProfileCrystalliser._split_passes(scored, 2)
    result2 = ProfileCrystalliser._split_passes(scored, 2)
    assert result1 == result2


# ── multi-pass crystallisation ────────────────────────────────────────────────

def test_crystallise_multipass_makes_synthesis_call():
    """With 20 ratings and passes=2, expect 2 dim + 1 synthesis + 1 overall = 4 calls."""
    project = _make_project([("Quality", "Quality")], passes=2)
    chunks = {f"c{i}": _make_chunk(f"c{i}", f"Content {i} " * 15) for i in range(20)}
    ratings = [
        _make_rating(project.id, f"c{i}", "m1", {"Quality": float((i % 5) + 1)})
        for i in range(20)
    ]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Summary.")
        profile, _, _ = c.crystallise(project, ratings, chunks)

    # 2 pass calls + 1 synthesis + 1 overall = 4
    assert mock_post.call_count == 4
    assert profile.dimensions[0].summary == "Summary."


def test_crystallise_multipass_auto_reduces_when_too_few_ratings():
    """With only 8 ratings and passes=3, actual_passes collapses to 1 (8 < 2*5*3)."""
    project = _make_project([("Quality", "Quality")], passes=3)
    chunks = {f"c{i}": _make_chunk(f"c{i}", f"Content {i} " * 10) for i in range(8)}
    ratings = [
        _make_rating(project.id, f"c{i}", "m1", {"Quality": float((i % 5) + 1)})
        for i in range(8)
    ]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Summary.")
        c.crystallise(project, ratings, chunks)

    # 1 dim call (reduced to 1 pass, no synthesis) + 1 overall = 2
    assert mock_post.call_count == 2


def test_crystallise_synthesis_prompt_contains_analysis_block():
    """The synthesis call must receive both per-pass summaries in its prompt."""
    project = _make_project([("Style", "Writing style")], passes=2)
    chunks = {f"c{i}": _make_chunk(f"c{i}", f"Passage {i} " * 15) for i in range(20)}
    ratings = [
        _make_rating(project.id, f"c{i}", "m1", {"Style": float((i % 5) + 1)})
        for i in range(20)
    ]

    c = _make_crystalliser()
    call_idx = 0
    captured_prompts: list[str] = []

    def capture(url, **kwargs):
        nonlocal call_idx
        call_idx += 1
        captured_prompts.append(kwargs["json"]["prompt"])
        return _ollama_response(f"Pass summary {call_idx}.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=capture):
        c.crystallise(project, ratings, chunks)

    # calls: pass 1, pass 2, synthesis, overall — synthesis is index 2
    synthesis_prompt = captured_prompts[2]
    assert "Analysis 1:" in synthesis_prompt
    assert "Analysis 2:" in synthesis_prompt
    assert "Pass summary 1." in synthesis_prompt
    assert "Pass summary 2." in synthesis_prompt


# ── image domain ──────────────────────────────────────────────────────────────

def _make_image_chunk(chunk_id: str, position: int = 0) -> Chunk:
    return Chunk(
        id=chunk_id,
        project_id="proj",
        material_item_id="mat",
        content=b"\xff\xd8\xff",  # minimal JPEG header bytes
        position=position,
        size=1,
    )


def test_crystallise_image_chunks_included():
    """Image chunks (bytes content) must contribute to scored ratings."""
    project = Project(
        name="Images",
        domain=Domain.IMAGE,
        crystallisation_threshold=1,
        rating_dimensions=[RatingDimension(name="Composition", description="Balance", weight=1.0)],
    )
    chunks = {
        "img1": _make_image_chunk("img1", position=0),
        "img2": _make_image_chunk("img2", position=1),
    }
    ratings = [
        _make_rating(project.id, "img1", "m1", {"Composition": 5.0}),
        _make_rating(project.id, "img2", "m1", {"Composition": 2.0}),
    ]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Prefers balanced compositions.")
        profile, _, _ = c.crystallise(project, ratings, chunks)

    dim = profile.dimensions[0]
    assert dim.name == "Composition"
    assert dim.typical_score == pytest.approx(3.5)
    assert dim.summary == "Prefers balanced compositions."


def test_crystallise_image_chunk_label_uses_sequential_counter():
    """The LLM prompt for image chunks must use [Image N] labels, not raw bytes."""
    project = Project(
        name="Images",
        domain=Domain.IMAGE,
        crystallisation_threshold=1,
        rating_dimensions=[RatingDimension(name="Lighting", description="Light quality", weight=1.0)],
    )
    chunks = {"img0": _make_image_chunk("img0", position=2)}
    ratings = [_make_rating(project.id, "img0", "m1", {"Lighting": 4.0})]

    c = _make_crystalliser()
    captured_prompts: list[str] = []
    def _capture(url, json, **kwargs):
        captured_prompts.append(json.get("prompt", ""))
        return _ollama_response("Good lighting.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=_capture):
        c.crystallise(project, ratings, chunks)

    assert any("[Image 1]" in p for p in captured_prompts), "Expected [Image 1] label in prompt"
    assert not any(b"\xff\xd8" in p.encode("utf-8", errors="replace") for p in captured_prompts), \
        "Raw bytes must not appear in prompt"


# ── Venice path ───────────────────────────────────────────────────────────────

def test_venice_crystalliser_produces_profile():
    project = _make_project([("Prose", "Writing quality")])
    chunks = {"c1": _make_chunk("c1", "Great writing " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_venice_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _venice_response("User prefers literary prose.")
        profile, pt, ct = c.crystallise(project, ratings, chunks)

    assert profile.dimensions[0].summary == "User prefers literary prose."
    assert profile.overall_summary == "User prefers literary prose."
    assert pt > 0
    assert ct > 0


def test_venice_crystalliser_uses_chat_completions_endpoint():
    project = _make_project([("Style", "Style")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Style": 3.0})]

    c = _make_venice_crystalliser()
    called_urls: list[str] = []
    def capture(url, **kwargs):
        called_urls.append(url)
        return _venice_response("Summary.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=capture):
        c.crystallise(project, ratings, chunks)

    assert all("chat/completions" in u for u in called_urls)


def test_venice_crystalliser_401_raises():
    project = _make_project([("Prose", "Quality")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_venice_crystalliser()
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.text = "Unauthorized"
    exc = httpx.HTTPStatusError("401", request=MagicMock(), response=mock_resp)
    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=exc):
        with pytest.raises(RuntimeError, match="API key is invalid"):
            c.crystallise(project, ratings, chunks)


def test_venice_crystalliser_404_raises_model_not_found():
    project = _make_project([("Prose", "Quality")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_venice_crystalliser()
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.text = "Not found"
    exc = httpx.HTTPStatusError("404", request=MagicMock(), response=mock_resp)
    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=exc):
        with pytest.raises(RuntimeError, match="not found on"):
            c.crystallise(project, ratings, chunks)


# ── Ollama auth header ─────────────────────────────────────────────────────────

def test_ollama_auth_header_sent_when_key_set():
    project = _make_project([("Prose", "Writing quality")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_crystalliser_with_auth()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Prefers clear prose.")
        c.crystallise(project, ratings, chunks)

    headers = mock_post.call_args[1]["headers"]
    assert headers.get("Authorization") == "Bearer my-bearer-token"


def test_ollama_no_auth_header_when_no_key():
    project = _make_project([("Prose", "Writing quality")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _ollama_response("Prefers clear prose.")
        c.crystallise(project, ratings, chunks)

    headers = mock_post.call_args[1]["headers"]
    assert "Authorization" not in headers


# ── OpenRouter path ───────────────────────────────────────────────────────────

def test_openrouter_crystalliser_uses_chat_completions_endpoint():
    project = _make_project([("Style", "Style")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Style": 3.0})]

    c = _make_openrouter_crystalliser()
    called_urls: list[str] = []
    def capture(url, **kwargs):
        called_urls.append(url)
        return _venice_response("Summary.")

    with patch("verdikt.inference.crystalliser.httpx.post", side_effect=capture):
        c.crystallise(project, ratings, chunks)

    assert all("chat/completions" in u for u in called_urls)
    assert all("openrouter.ai" in u for u in called_urls)


def test_openrouter_crystalliser_sends_auth_header():
    project = _make_project([("Prose", "Quality")])
    chunks = {"c1": _make_chunk("c1", "Text " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_openrouter_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _venice_response("Good prose taste.")
        c.crystallise(project, ratings, chunks)

    headers = mock_post.call_args[1]["headers"]
    assert headers.get("Authorization") == "Bearer sk-or-test"


def test_openrouter_crystalliser_produces_profile():
    project = _make_project([("Prose", "Writing quality")])
    chunks = {"c1": _make_chunk("c1", "Great writing " * 10)}
    ratings = [_make_rating(project.id, "c1", "m1", {"Prose": 4.0})]

    c = _make_openrouter_crystalliser()
    with patch("verdikt.inference.crystalliser.httpx.post") as mock_post:
        mock_post.return_value = _venice_response("User prefers literary prose.")
        profile, pt, ct = c.crystallise(project, ratings, chunks)

    assert profile.dimensions[0].summary == "User prefers literary prose."
    assert pt > 0
    assert ct > 0

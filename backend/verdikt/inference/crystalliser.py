from __future__ import annotations

import base64
import json
import logging
import random
import time as _time
import uuid
from datetime import datetime, timezone

import httpx

log = logging.getLogger(__name__)

from verdikt.core.models import Chunk, DimensionProfile, PreferenceProfile, Project, Rating, RatingDimension
from verdikt.inference import ollama
from verdikt.inference.prompts import PROMPT_KEYS, load_prompts, render
from verdikt.inference.resolver import LLMTarget
from verdikt.llm_activity import bus as _bus


_TOP_N = 5


class ProfileCrystalliser:
    def __init__(
        self,
        target: LLMTarget,
        prompts: dict[str, str] | None = None,
        activity_user_id: str | None = None,
        max_context: int = 16384,
        ollama_timeout: float = 900.0,
    ) -> None:
        self._target = target
        self._max_context = max_context
        self._ollama_timeout = ollama_timeout
        self._context = 0  # context of the last Ollama call
        self.warnings: list[str] = []  # user-facing notes about the last crystallise() run
        self._prompts = prompts or dict(PROMPT_KEYS)
        self._activity_user_id = activity_user_id

    def crystallise(
        self,
        project: Project,
        ratings: list[Rating],
        chunks_by_id: dict[str, Chunk],
        current_version: int = 0,
        on_tokens: "Callable[[int, int], None] | None" = None,
    ) -> tuple[PreferenceProfile, int, int]:
        """Returns (profile, total_prompt_tokens, total_completion_tokens).

        on_tokens(prompt, completion) is called after each LLM call with running totals.
        """
        self.warnings = []
        dimensions: list[DimensionProfile] = []
        total_prompt = 0
        total_completion = 0

        log.info("crystalliser: project=%s dims=%d ratings=%d provider=%s model=%s",
                 project.id, len(project.rating_dimensions), len(ratings),
                 self._target.provider, self._target.model)

        for dim in project.rating_dimensions:
            # (score, text_content_or_description, image_bytes_or_None)
            scored: list[tuple[float, str | None, bytes | None]] = []
            for r in ratings:
                if r.skipped:
                    continue
                score = r.dimension_scores.get(dim.name)
                if score is None:
                    continue
                chunk = chunks_by_id.get(r.chunk_id)
                if chunk is None:
                    continue
                if isinstance(chunk.content, str):
                    scored.append((score, chunk.content, None))
                else:
                    img_bytes = chunk.content if isinstance(chunk.content, bytes) and chunk.content else None
                    scored.append((score, chunk.description, img_bytes))

            if not scored:
                dimensions.append(DimensionProfile(
                    name=dim.name,
                    description=dim.description,
                    summary="No ratings collected for this dimension yet.",
                    typical_score=0.0,
                ))
                continue

            is_image = any(img is not None for _, _, img in scored)
            domain_hint = "images" if is_image else "text passages"
            typical_score = sum(s[0] for s in scored) / len(scored)

            # Determine actual pass count: capped by how many groups of ≥2×_TOP_N we can form
            requested_passes = getattr(project, "crystallisation_passes", 1) or 1
            actual_passes = max(1, min(requested_passes, len(scored) // (2 * _TOP_N)))

            pass_summaries: list[str] = []

            fewest_examples = _TOP_N

            for pass_idx, group in enumerate(self._split_passes(scored, actual_passes)):
                pass_label = f"Crystallise · {dim.name}" if actual_passes == 1 else f"Crystallise · {dim.name} (pass {pass_idx + 1}/{actual_passes})"
                per_side = min(_TOP_N, len(group))
                while True:
                    prompt, images = self._dimension_prompt(dim, group, per_side, domain_hint, typical_score)
                    log.debug("crystalliser: calling LLM for dim '%s' pass %d/%d (project=%s)", dim.name, pass_idx + 1, actual_passes, project.id)
                    try:
                        raw, pt, ct = self._call_llm(prompt, images=images or None, context=pass_label)
                        break
                    except ollama.ContextOverflowError:
                        if per_side == 1:
                            raise
                        per_side -= 1
                        fewest_examples = min(fewest_examples, per_side)
                        log.warning("crystalliser: dim '%s' does not fit the context, retrying with %d examples per side (project=%s)",
                                    dim.name, per_side, project.id)
                total_prompt += pt
                total_completion += ct
                if on_tokens:
                    on_tokens(total_prompt, total_completion)
                try:
                    parsed = json.loads(raw)
                    val = parsed.get("summary", "")
                    pass_summary = (val.strip() if isinstance(val, str) else "") or ""
                except (json.JSONDecodeError, ValueError):
                    pass_summary = raw.strip()
                if pass_summary:
                    pass_summaries.append(pass_summary)

            if fewest_examples < _TOP_N:
                self.warnings.append(
                    f"{dim.name}: only the {fewest_examples} highest- and {fewest_examples} lowest-rated examples "
                    f"fitted the model's context, instead of up to {_TOP_N} each."
                )

            if len(pass_summaries) == 0:
                summary = "Unable to generate summary."
            elif len(pass_summaries) == 1:
                summary = pass_summaries[0]
            else:
                analyses_block = "\n\n".join(
                    f"Analysis {i + 1}:\n{s}" for i, s in enumerate(pass_summaries)
                )
                synth_prompt = render(
                    self._prompts.get("prompt.crystalliser.synthesis", PROMPT_KEYS["prompt.crystalliser.synthesis"]),
                    PASS_COUNT=str(len(pass_summaries)),
                    DIM_NAME=dim.name,
                    DIM_DESCRIPTION=dim.description,
                    ANALYSES_BLOCK=analyses_block,
                )
                log.debug("crystalliser: synthesising %d passes for dim '%s' (project=%s)", len(pass_summaries), dim.name, project.id)
                synth_raw, pt, ct = self._call_llm(synth_prompt, context=f"Crystallise · {dim.name} (synthesis)")
                total_prompt += pt
                total_completion += ct
                if on_tokens:
                    on_tokens(total_prompt, total_completion)
                try:
                    parsed = json.loads(synth_raw)
                    val = parsed.get("summary", "")
                    summary = (val.strip() if isinstance(val, str) else "") or pass_summaries[0]
                except (json.JSONDecodeError, ValueError):
                    summary = synth_raw.strip() or pass_summaries[0]

            dimensions.append(DimensionProfile(
                name=dim.name,
                description=dim.description,
                summary=summary,
                typical_score=round(typical_score, 2),
            ))

        dimensions_list = "\n".join(
            f"- {d.name} (avg score {d.typical_score:.1f}/5): {d.summary}"
            for d in dimensions
        )
        overall_prompt = render(
            self._prompts.get("prompt.crystalliser.overall", PROMPT_KEYS["prompt.crystalliser.overall"]),
            DIM_COUNT=str(len(dimensions)),
            DIMENSIONS_LIST=dimensions_list,
        )
        overall_raw, opt, oct = self._call_llm(overall_prompt, context="Crystallise · Overall")
        total_prompt += opt
        total_completion += oct
        if on_tokens:
            on_tokens(total_prompt, total_completion)
        try:
            overall_parsed = json.loads(overall_raw)
            val = overall_parsed.get("summary", "")
            overall_summary = (val.strip() if isinstance(val, str) else "") or "Unable to generate summary."
        except (json.JSONDecodeError, ValueError):
            overall_summary = overall_raw.strip() or "Unable to generate summary."

        non_skipped = [r for r in ratings if not r.skipped]
        profile = PreferenceProfile(
            id=str(uuid.uuid4()),
            project_id=project.id,
            version=current_version + 1,
            dimensions=dimensions,
            overall_summary=overall_summary,
            rating_count=len(non_skipped),
            created_at=datetime.now(timezone.utc),
        )
        return profile, total_prompt, total_completion

    def _dimension_prompt(
        self,
        dim: RatingDimension,
        group: list[tuple[float, str | None, bytes | None]],
        per_side: int,
        domain_hint: str,
        typical_score: float,
    ) -> tuple[str, list[bytes]]:
        """Prompt with the per_side highest- and lowest-rated examples, and its images in order."""
        group_sorted = sorted(group, key=lambda x: x[0])
        bottom = group_sorted[:per_side]
        top = group_sorted[-per_side:]
        score_range = group_sorted[-1][0] - group_sorted[0][0]

        # Images become [Image N] references; their bytes are collected in the same order
        images: list[bytes] = []

        def _fmt(score: float, content: str | None, img_bytes: bytes | None) -> str:
            if img_bytes is not None:
                images.append(img_bytes)
                label = f"[Image {len(images)}]"
                if content:
                    label += f" — {content}"
                return f'<example score="{score:.1f}">\n{label}\n</example>\n\n'
            return f'<example score="{score:.1f}">\n{content}\n</example>\n\n'

        examples_text = f"Highest-rated examples (scores {top[0][0]:.1f}–{top[-1][0]:.1f}):\n\n"
        for s, c, i in reversed(top):
            examples_text += _fmt(s, c, i)
        examples_text += f"---\n\nLowest-rated examples (scores {bottom[0][0]:.1f}–{bottom[-1][0]:.1f}):\n\n"
        for s, c, i in bottom:
            examples_text += _fmt(s, c, i)

        if score_range < 1.0:
            contrast_instruction = (
                f"Note: the scores are tightly clustered ({group_sorted[0][0]:.1f}–{group_sorted[-1][0]:.1f}), "
                f"so there is little contrast between 'high' and 'low' here. "
                f"Instead, describe the common properties shared across all examples that explain "
                f"why this dimension scores {'consistently high' if typical_score >= 3.0 else 'consistently low'}."
            )
        else:
            contrast_instruction = (
                "Compare the highest-rated and lowest-rated examples. "
                "Identify the specific, concrete properties that are present in the high-scoring "
                "examples but absent or reversed in the low-scoring ones."
            )

        prompt = render(
            self._prompts.get("prompt.crystalliser.dimension", PROMPT_KEYS["prompt.crystalliser.dimension"]),
            DOMAIN=domain_hint,
            DIM_NAME=dim.name,
            DIM_DESCRIPTION=dim.description,
            EXAMPLES=examples_text,
            CONTRAST_INSTRUCTION=contrast_instruction,
        )
        return prompt, images

    @staticmethod
    def _split_passes(
        scored: list[tuple[float, str | None, bytes | None]],
        passes: int,
    ) -> list[list[tuple[float, str | None, bytes | None]]]:
        """Shuffle scored and divide into `passes` non-overlapping groups of equal size."""
        rng = random.Random(len(scored))
        shuffled = scored.copy()
        rng.shuffle(shuffled)
        group_size = len(shuffled) // passes
        return [shuffled[i * group_size:(i + 1) * group_size] for i in range(passes)]

    def _call_llm(self, prompt: str, images: list[bytes] | None = None, context: str = "Crystallise") -> tuple[str, int, int]:
        event_id = None
        if self._activity_user_id:
            event_id = _bus.start(
                user_id=self._activity_user_id,
                context=context,
                provider=self._target.provider,
                model=self._target.model,
                prompt=prompt,
                image_count=len(images) if images else 0,
            )
        t0 = _time.monotonic()
        try:
            if self._target.provider in ("venice", "openrouter"):
                result = self._call_openai_compat(prompt, images)
            else:
                result = self._call_ollama(prompt, images)
        except Exception as exc:
            if event_id:
                _bus.error(self._activity_user_id, event_id, str(exc), int((_time.monotonic() - t0) * 1000))
            raise
        if event_id:
            _bus.complete(self._activity_user_id, event_id, result[0], result[1], result[2], int((_time.monotonic() - t0) * 1000))
        return result

    def _call_openai_compat(self, prompt: str, images: list[bytes] | None = None) -> tuple[str, int, int]:
        if images:
            content: object = [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(img).decode()}"}}
                for img in images
            ]
            content.append({"type": "text", "text": prompt})  # type: ignore[union-attr]
        else:
            content = prompt
        try:
            resp = httpx.post(
                f"{self._target.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._target.api_key}"},
                json={
                    "model": self._target.model,
                    "messages": [{"role": "user", "content": content}],
                    "response_format": {"type": "json_object"},
                },
                timeout=120.0,
            )
            resp.raise_for_status()
        except httpx.ConnectError as exc:
            raise RuntimeError(f"Cannot reach {self._target.provider} API at {self._target.base_url}.") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            body = exc.response.text[:300]
            provider = self._target.provider.capitalize()
            if status == 401:
                raise RuntimeError(f"{provider} API key is invalid or expired.") from exc
            if status == 404:
                raise RuntimeError(
                    f"Model '{self._target.model}' not found on {provider}. "
                    "Sync models and check the project's model setting."
                ) from exc
            raise RuntimeError(f"{provider} API returned {status}: {body}") from exc

        data = resp.json()
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        return text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)

    def _call_ollama(self, prompt: str, images: list[bytes] | None = None) -> tuple[str, int, int]:
        try:
            rdata, self._context = ollama.generate(
                self._target, prompt, [base64.b64encode(img).decode() for img in images or []],
                max_context=self._max_context, timeout=self._ollama_timeout, min_context=self._context,
            )
        except ollama.ContextOverflowError:
            self._context = self._max_context
            raise
        return rdata.get("response", ""), rdata.get("prompt_eval_count", 0), rdata.get("eval_count", 0)

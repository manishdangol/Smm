"""Guarded AI post drafting for the Facebook page manager.

The generator builds a strict prompt, calls an OpenAI-compatible chat API, and
validates the result before returning a `PostDraft`. Drafts that violate core
guardrails are rejected so callers can retry, fall back, or record attention.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence

from smm.config import Settings
from smm.models import PostDraft, TopicCandidate

_DISALLOWED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(i|we)\s+(?:personally\s+)?(?:tested|tried|used|bought|purchased|subscribed|signed up for)\b",
            re.IGNORECASE,
        ),
        "disallowed hands-on claim",
    ),
    (
        re.compile(
            r"\b(?:i|we)\s+(?:was|were)\s+on\s+the\s+(?:pro|paid|premium|enterprise)\s+plan\b",
            re.IGNORECASE,
        ),
        "disallowed paid-plan hands-on claim",
    ),
    (
        re.compile(
            r"\b(?:step[- ]by[- ]step|walkthrough|tutorial)\b.*\b(?:pro|paid|premium|enterprise)\b",
            re.IGNORECASE,
        ),
        "disallowed paid-only walkthrough cue",
    ),
    (
        re.compile(
            r"\b(?:pro|paid|premium|enterprise)\b.*\b(?:step[- ]by[- ]step|walkthrough|tutorial)\b",
            re.IGNORECASE,
        ),
        "disallowed paid-only walkthrough cue",
    ),
)

_HALLUCINATION_MARKERS: tuple[str, ...] = (
    "as an ai language model",
    "i cannot browse",
    "i can't browse",
    "i don't have access to the internet",
    "i do not have access to the internet",
    "according to a study i made up",
)


def _normalize_text(text: str) -> str:
    return " ".join(text.split()).casefold()


def _content_hash(text: str) -> str:
    return hashlib.sha256(_normalize_text(text).encode("utf-8")).hexdigest()[:16]


def _build_prompt(topic: TopicCandidate, recent_posts: Sequence[str]) -> str:
    recent = "\n".join(f"- {post[:180]}" for post in recent_posts[-5:] if post.strip())
    recent_block = recent or "- (none)"
    return (
        "You write short, practical Facebook posts in English for a page about "
        "free AI tools, AI news, and free-tier how-tos.\n\n"
        "Hard guardrails:\n"
        "- Focus on free AI tools, AI news, and free-tier how-tos.\n"
        "- No paid tool access. Do not claim hands-on experience with paid tools or paid plans. "
        "No paid-tool hands-on claims or paid-only walkthroughs.\n"
        "- If mentioning a paid plan, only use verifiable official public info and include: "
        "\"check current pricing/features.\"\n"
        "- No fake citations, no invented sources, and no copied article bodies.\n"
        "- No sensitive advice: no medical, legal, financial, political persuasion, or harmful guidance.\n"
        "- Keep it Facebook-friendly, clear, and useful. Include a practical takeaway. "
        "Optional short question CTA.\n"
        "- Output must be the post text only. Do not include markdown fences or JSON unless asked.\n\n"
        f"Topic title: {topic.title}\n"
        f"Topic summary: {topic.summary}\n"
        f"Source name: {topic.source_name}\n"
        f"Source URL: {topic.source_url}\n\n"
        "Recent posts to avoid repeating:\n"
        f"{recent_block}\n\n"
        "Write one original English Facebook post draft."
    )


def call_llm(prompt: str, *, settings: Settings) -> dict[str, str] | str:
    """Call an OpenAI-compatible chat completions API.

    Tests patch this function. Production uses the configured OpenAI client.
    """
    from openai import OpenAI

    client_kwargs = {"api_key": settings.openai_api_key}
    if settings.openai_base_url:
        client_kwargs["base_url"] = settings.openai_base_url
    client = OpenAI(**client_kwargs)
    response = client.chat.completions.create(
        model=settings.openai_model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a careful social media writer. Follow guardrails exactly. "
                    "Never invent facts or claim hands-on use you did not have."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        temperature=0.7,
    )
    text = (response.choices[0].message.content or "").strip()
    return {"text": text}


def _extract_text(result: dict[str, str] | str) -> str:
    if isinstance(result, dict):
        if "text" not in result:
            raise ValueError("LLM result missing required 'text' key")
        text = result.get("text")
        if not isinstance(text, str):
            return ""
        return text.strip()
    if isinstance(result, str):
        raw = result.strip()
        if not raw:
            return ""
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        if isinstance(parsed, dict):
            if "text" not in parsed:
                raise ValueError("LLM JSON result missing required 'text' key")
            text = parsed.get("text")
            if not isinstance(text, str):
                return ""
            return text.strip()
        return raw
    return str(result).strip()


def _validate_text(text: str, *, settings: Settings, recent_posts: Sequence[str]) -> list[str]:
    if not text or not text.strip():
        raise ValueError("Generated post is empty")

    stripped = text.strip()
    lowered = stripped.casefold()

    for marker in _HALLUCINATION_MARKERS:
        if marker in lowered:
            raise ValueError(f"Generated post contains hallucination marker: {marker}")

    if len(stripped) > settings.max_post_chars:
        raise ValueError(
            f"Generated post too long: {len(stripped)} > max_post_chars {settings.max_post_chars}"
        )

    safety_notes: list[str] = []
    for pattern, note in _DISALLOWED_PATTERNS:
        if pattern.search(stripped):
            safety_notes.append(note)
            raise ValueError(f"Generated post contains disallowed guardrail content: {note}")

    draft_hash = _content_hash(stripped)
    recent_hashes = {_content_hash(post) for post in recent_posts if post and post.strip()}
    if draft_hash in recent_hashes:
        raise ValueError("Generated post duplicates recent content hash")

    return safety_notes


def _fallback_post(settings: Settings, topic: TopicCandidate) -> str:
    source_hint = f" Source: {topic.source_url}" if topic.source_url else ""
    base = (
        "Free AI tip: try a free AI tool or a free tier to speed up a small task today. "
        "Pick one simple workflow, review the output carefully, and keep what saves you time. "
        "If a paid plan comes up, check current pricing/features before deciding."
        f"{source_hint}"
    ).strip()
    if len(base) <= settings.max_post_chars:
        return base
    short = (
        "Free AI tip: try a free AI tool for one small task and review the result carefully. "
        "If a paid plan comes up, check current pricing/features."
    )
    return short[: settings.max_post_chars].strip()


def generate_post(
    settings: Settings,
    topic: TopicCandidate,
    recent_posts: list[str],
) -> PostDraft:
    """Generate a guarded post draft for a discovered topic."""

    prompt = _build_prompt(topic, recent_posts)
    last_error: ValueError | None = None
    for _ in range(3):
        attempt_prompt = prompt
        if last_error is not None:
            attempt_prompt = (
                prompt
                + "\n\nThe previous draft was rejected: "
                + str(last_error)
                + "\nRewrite it safely. Keep it original, practical, and within guardrails."
            )
        try:
            result = call_llm(attempt_prompt, settings=settings)
            text = _extract_text(result)
            safety_notes = _validate_text(text, settings=settings, recent_posts=recent_posts)
            normalized = text.strip()
            return PostDraft(
                text=normalized,
                topic_hash=topic.topic_hash,
                content_hash=_content_hash(normalized),
                source_url=topic.source_url,
                topic=topic.title,
                safety_notes=safety_notes,
            )
        except ValueError as exc:
            last_error = exc

    assert last_error is not None
    err = str(last_error).casefold()
    # Empty/hallucination/malformed outputs indicate a failing model; raise so
    # callers can log/alert rather than silently publishing generic content.
    # Fallback is reserved for banned hands-on/paid-only walkthrough cues.
    if (
        "too long" in err
        or "duplicate" in err
        or "empty" in err
        or "hallucination" in err
        or "missing required 'text' key" in err
    ):
        raise last_error

    fallback = _fallback_post(settings, topic)
    safety_notes = _validate_text(fallback, settings=settings, recent_posts=recent_posts)
    safety_notes.append(f"fallback_used:{last_error}")
    return PostDraft(
        text=fallback,
        topic_hash=topic.topic_hash,
        content_hash=_content_hash(fallback),
        source_url=topic.source_url,
        topic=topic.title,
        safety_notes=safety_notes,
    )

"""Tests for guarded AI post generation."""

from __future__ import annotations

import pytest

from smm.content.generator import generate_post
from smm.models import TopicCandidate


@pytest.fixture
def topic() -> TopicCandidate:
    return TopicCandidate(
        title="New free AI image tool launches",
        summary="A free browser-based AI tool for quick image drafts.",
        source_url="https://example.com/free-ai-image-tool",
        source_name="Example News",
        published_at="2026-11-29T10:00:00+00:00",
        topic_hash="topic-123",
    )


def test_generate_post_uses_guardrail_prompt(mocker, settings, topic):
    client = mocker.patch(
        "smm.content.generator.call_llm",
        return_value={"text": "Hook...\nTip..."},
    )
    draft = generate_post(settings, topic, recent_posts=[])

    prompt = client.call_args.args[0]
    assert "free ai tools" in prompt.lower()
    assert (
        "no paid-tool hands-on claims" in prompt.lower()
        or "do not claim hands-on" in prompt.lower()
    )
    assert "check current pricing/features" in prompt.lower()
    assert draft.topic_hash == topic.topic_hash


def test_generate_post_rejects_empty_or_hallucination_marker(mocker, settings, topic):
    mocker.patch("smm.content.generator.call_llm", return_value={"text": ""})
    with pytest.raises(ValueError):
        generate_post(settings, topic, recent_posts=[])

    mocker.patch(
        "smm.content.generator.call_llm",
        return_value={"text": "As an AI language model, I cannot browse..."},
    )
    with pytest.raises(ValueError):
        generate_post(settings, topic, recent_posts=[])


def test_generate_post_rejects_too_long(mocker, settings, topic, monkeypatch):
    monkeypatch.setattr(settings, "max_post_chars", 30)
    mocker.patch(
        "smm.content.generator.call_llm",
        return_value={"text": "x" * 31},
    )
    with pytest.raises(ValueError, match="too long|max_post_chars|length"):
        generate_post(settings, topic, recent_posts=[])


def test_generate_post_rejects_disallowed_hands_on_claim(mocker, settings, topic):
    mocker.patch(
        "smm.content.generator.call_llm",
        return_value={
            "text": "I tested the Pro plan myself and it was amazing. Try this free tip!"
        },
    )
    draft = generate_post(settings, topic, recent_posts=[])
    assert "i tested the pro plan" not in draft.text.lower()
    assert "fallback_used" in " ".join(draft.safety_notes).lower()


def test_generate_post_rejects_duplicate_recent_content(mocker, settings, topic):
    text = "Free AI tip: use a free image tool to draft ideas quickly."
    mocker.patch("smm.content.generator.call_llm", return_value={"text": text})
    with pytest.raises(ValueError, match="duplicate|recent"):
        generate_post(settings, topic, recent_posts=[text])


def test_generate_post_computes_content_hash(settings, topic, mocker):
    mocker.patch(
        "smm.content.generator.call_llm",
        return_value={"text": "Free AI tip: try this free tool."},
    )
    draft = generate_post(settings, topic, recent_posts=[])
    assert draft.content_hash
    assert len(draft.content_hash) >= 8
    assert draft.source_url == topic.source_url
    assert "topic-123" == draft.topic_hash


def test_generate_post_prompt_includes_required_guardrails(mocker, settings, topic):
    client = mocker.patch(
        "smm.content.generator.call_llm",
        return_value={"text": "Practical free AI tip."},
    )
    generate_post(settings, topic, recent_posts=[])
    prompt = client.call_args.args[0].lower()
    assert "no fake citations" in prompt
    assert "no copied article bodies" in prompt
    assert "free-tier how-tos" in prompt


def test_generate_post_falls_back_on_paid_only_walkthrough(mocker, settings, topic):
    mocker.patch(
        "smm.content.generator.call_llm",
        return_value={
            "text": "Here is a step-by-step walkthrough for the Premium plan setup."
        },
    )
    draft = generate_post(settings, topic, recent_posts=[])
    assert "step-by-step walkthrough" not in draft.text.lower()
    assert "free ai tip" in draft.text.lower()
    assert any("fallback_used" in note.lower() for note in draft.safety_notes)


def test_generate_post_rejects_json_missing_text_key(mocker, settings, topic):
    mocker.patch(
        "smm.content.generator.call_llm",
        return_value={"post": "Looks fine but wrong key"},
    )
    with pytest.raises(ValueError, match="text"):
        generate_post(settings, topic, recent_posts=[])

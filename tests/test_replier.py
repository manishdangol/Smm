"""Tests for guarded comment reply drafting."""

from __future__ import annotations

import json

import pytest

from smm.comments.classifier import classify_comment
from smm.comments.replier import draft_reply
from smm.models import Classification, CommentCandidate, ReplyDecision

POST_CONTEXT = "Post: a free AI tool for drafting short captions."


def _comment(text: str = "Great tip!", lang: str = "en") -> CommentCandidate:
    return CommentCandidate(text=text, lang=lang, post_url="https://www.facebook.com/testpage/posts/1")


@pytest.fixture
def reply_decision() -> ReplyDecision:
    return ReplyDecision(classification=Classification.REPLY, confidence=0.9)


def test_draft_reply_is_concise_and_safe(mocker, settings, reply_decision):
    llm = mocker.patch(
        "smm.comments.replier.call_llm",
        return_value={"text": "Glad it helped! Try the free tier first."},
    )
    reply = draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=reply_decision)
    assert reply == "Glad it helped! Try the free tier first."
    assert len(reply) <= 500
    assert "DM" not in reply.upper()
    prompt = llm.call_args.args[0].lower()
    assert "no dm" in prompt
    assert "no arguing" in prompt
    assert "verifiable official public info" in prompt
    assert "untrusted data" in prompt


def test_draft_reply_never_uses_llm_for_non_reply_decisions(mocker, settings):
    llm = mocker.patch("smm.comments.replier.call_llm", return_value={"text": "public reply"})
    for classification in (Classification.SKIP, Classification.FLAG):
        decision = ReplyDecision(classification=classification, confidence=1.0)
        with pytest.raises(ValueError, match="reply"):
            draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=decision)
    llm.assert_not_called()


@pytest.mark.parametrize(
    "banned",
    [
        "Sure! DM me your email and I'll help.",
        "I can DM you the link.",
        "Message me privately on WhatsApp.",
        "I tested the Pro plan myself; it was great.",
        "As an AI language model, I cannot verify that.",
        "Guaranteed results if you buy the paid plan!",
    ],
)
def test_draft_reply_rejects_banned_phrases(mocker, settings, reply_decision, banned):
    mocker.patch("smm.comments.replier.call_llm", return_value={"text": banned})
    with pytest.raises(ValueError, match="banned|guardrail|unsafe"):
        draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=reply_decision)


def test_draft_reply_truncates_long_output(mocker, settings, reply_decision, monkeypatch):
    monkeypatch.setattr(settings, "max_reply_chars", 40)
    mocker.patch(
        "smm.comments.replier.call_llm",
        return_value={"text": "This is a very long reply that should be truncated safely for Facebook."},
    )
    reply = draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=reply_decision)
    assert 0 < len(reply) <= 40


@pytest.mark.parametrize(
    "bad_result",
    [
        {"text": ""},
        {"post": "wrong key"},
        "",
        json.dumps(["not a reply"]),
    ],
)
def test_draft_reply_rejects_empty_or_malformed_llm_result(mocker, settings, reply_decision, bad_result):
    mocker.patch("smm.comments.replier.call_llm", return_value=bad_result)
    with pytest.raises(ValueError, match="empty|text"):
        draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=reply_decision)


def test_draft_reply_handles_json_string_result(mocker, settings, reply_decision):
    mocker.patch(
        "smm.comments.replier.call_llm",
        return_value=json.dumps({"text": "Try the free tier first."}),
    )
    reply = draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=reply_decision)
    assert reply == "Try the free tier first."


def test_draft_reply_rejects_low_confidence(mocker, settings):
    """A directly constructed REPLY decision cannot bypass the 0.75 gate."""

    llm = mocker.patch("smm.comments.replier.call_llm", return_value={"text": "Sure, glad to help!"})
    decision = ReplyDecision(
        classification=Classification.REPLY,
        confidence=settings.min_reply_confidence - 0.01,
    )
    with pytest.raises(ValueError, match="confidence"):
        draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=decision)
    llm.assert_not_called()


def test_draft_reply_rejects_unknown_decision_language(mocker, settings):
    """A REPLY decision with an undetectable language must not reach the LLM."""

    llm = mocker.patch("smm.comments.replier.call_llm", return_value={"text": "Sure!"})
    decision = ReplyDecision(
        classification=Classification.REPLY,
        confidence=0.9,
        language="unknown",
    )
    with pytest.raises(ValueError, match="language"):
        draft_reply(settings, _comment(lang="es"), post_context=POST_CONTEXT, decision=decision)
    llm.assert_not_called()


def test_draft_reply_wraps_llm_failure(mocker, settings, reply_decision):
    """Provider errors surface as ValueError so the job layer can flag, not abort."""

    mocker.patch("smm.comments.replier.call_llm", side_effect=RuntimeError("provider down"))
    with pytest.raises(ValueError, match="provider down"):
        draft_reply(settings, _comment(), post_context=POST_CONTEXT, decision=reply_decision)


def test_draft_reply_prompt_uses_comment_language(mocker, settings):
    llm = mocker.patch("smm.comments.replier.call_llm", return_value={"text": "Gracias por tu comentario."})
    decision = ReplyDecision(classification=Classification.REPLY, confidence=0.9, language="es")
    reply = draft_reply(
        settings,
        _comment("Gracias, muy útil.", lang="es"),
        post_context=POST_CONTEXT,
        decision=decision,
    )
    assert reply == "Gracias por tu comentario."
    assert "comment language: es" in llm.call_args.args[0].lower()


def test_replier_flags_non_english_ambiguous(mocker, settings):
    """Ambiguous comments with an unknown language are flagged before any LLM call."""

    llm = mocker.patch(
        "smm.comments.classifier.call_llm",
        side_effect=AssertionError("LLM must not be called for unknown-language comments"),
    )
    decision = classify_comment(
        settings,
        CommentCandidate(text="...ambiguous...", lang="unknown"),
        post_context="...",
    )
    assert decision.classification == Classification.FLAG
    llm.assert_not_called()

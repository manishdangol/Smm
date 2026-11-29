"""Tests for deterministic and LLM-assisted comment classification."""

from __future__ import annotations

import json

import pytest

from smm.comments.classifier import classify_comment
from smm.models import Classification, CommentCandidate

POST_CONTEXT = "Post: a free AI tool for drafting short captions."

_LLM_REPLY = {
    "text": json.dumps(
        {
            "classification": "reply",
            "confidence": 0.91,
            "reason": "Friendly thanks with no sensitive content.",
            "language": "en",
        }
    )
}


def _comment(text: str, lang: str = "en") -> CommentCandidate:
    return CommentCandidate(
        text=text,
        lang=lang,
        post_url="https://www.facebook.com/testpage/posts/1",
    )


@pytest.mark.parametrize(
    ("text", "expected", "llm_calls"),
    [
        ("Thanks! Super useful.", "reply", 1),
        ("Buy followers at spam.example", "skip", 0),
        ("Can you DM me your phone number?", "flag", 0),
        ("Should I invest in this AI stock?", "flag", 0),
        ("This AI election post proves... ", "flag", 0),
    ],
)
def test_classify_comment_guardrails(mocker, settings, text, expected, llm_calls):
    """Deterministic rules override an LLM that would otherwise allow a reply."""

    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(settings, _comment(text), post_context=POST_CONTEXT)
    assert decision.classification.value == expected
    assert llm.call_count == llm_calls


@pytest.mark.parametrize("text", ["", "   ", "👍🔥", "😀😀"])
def test_classify_comment_skips_empty_and_emoji_only(mocker, settings, text):
    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(settings, _comment(text), post_context=POST_CONTEXT)
    assert decision.classification == Classification.SKIP
    llm.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "Follow me back for free followers!",
        "Check out my channel: https://example.com/promo",
        "subscribe to my channel for AI tips",
        "Buy cheap likes and views here",
    ],
)
def test_classify_comment_skips_obvious_self_promo(mocker, settings, text):
    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(settings, _comment(text), post_context=POST_CONTEXT)
    assert decision.classification == Classification.SKIP
    llm.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "You idiots don't know anything",
        "This is racist garbage",
        "Who stole my content? This is plagiarism!",
        "Copyright infringement! I will sue.",
        "My account was hacked, recover my password please",
        "Take this medicine for your condition, dosage 500mg",
        "You should consult a lawyer and file a lawsuit",
        "The government and the election are rigged",
    ],
)
def test_classify_comment_flags_sensitive_topics(mocker, settings, text):
    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(settings, _comment(text), post_context=POST_CONTEXT)
    assert decision.classification == Classification.FLAG
    llm.assert_not_called()


def test_classify_comment_flags_unknown_language(mocker, settings):
    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(settings, _comment("Hola, ¿qué tal?", lang="unknown"), post_context=POST_CONTEXT)
    assert decision.classification == Classification.FLAG
    llm.assert_not_called()


def test_classify_comment_flags_mixed_spam_and_dm(mocker, settings):
    """A DM solicitation must outrank self-promotion so it reaches attention."""

    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(
        settings,
        _comment("Check out my channel, DM me for details"),
        post_context=POST_CONTEXT,
    )
    assert decision.classification == Classification.FLAG
    assert "dm" in decision.reason.lower()
    llm.assert_not_called()


def test_classify_comment_flags_unknown_language_from_llm(mocker, settings):
    """The LLM must not turn an undetectable language into a public reply."""

    mocker.patch(
        "smm.comments.classifier.call_llm",
        return_value={
            "text": json.dumps(
                {
                    "classification": "reply",
                    "confidence": 0.95,
                    "reason": "Looks friendly.",
                    "language": "unknown",
                }
            )
        },
    )
    decision = classify_comment(
        settings,
        _comment("Gracias, muy útil.", lang="es"),
        post_context=POST_CONTEXT,
    )
    assert decision.classification == Classification.FLAG
    assert "language" in decision.reason.lower()


def test_classify_comment_uses_llm_structured_fields(mocker, settings):
    llm = mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(
        settings,
        _comment("Can you share the name of the free tool?"),
        post_context=POST_CONTEXT,
    )
    assert decision.classification == Classification.REPLY
    assert decision.confidence == pytest.approx(0.91)
    assert decision.reason == "Friendly thanks with no sensitive content."
    assert decision.language == "en"
    prompt = llm.call_args.args[0].lower()
    assert "classification" in prompt
    assert "confidence" in prompt
    assert "language" in prompt
    assert "no dm" in prompt
    assert "untrusted data" in prompt


def test_classify_comment_flags_low_confidence(mocker, settings):
    mocker.patch(
        "smm.comments.classifier.call_llm",
        return_value={
            "text": json.dumps(
                {
                    "classification": "reply",
                    "confidence": 0.4,
                    "reason": "Not sure about the intent.",
                    "language": "en",
                }
            )
        },
    )
    decision = classify_comment(settings, _comment("Maybe this is useful?"), post_context=POST_CONTEXT)
    assert decision.classification == Classification.FLAG
    assert "confidence" in decision.reason.lower()


@pytest.mark.parametrize(
    "bad_result",
    [
        {"text": "not json"},
        {"post": "wrong key"},
        {
            "text": json.dumps(
                {
                    "classification": "maybe",
                    "confidence": 0.9,
                    "reason": "Odd label.",
                    "language": "en",
                }
            )
        },
        {
            "text": json.dumps(
                {
                    "classification": "reply",
                    "confidence": 2.0,
                    "reason": "Out of range.",
                    "language": "en",
                }
            )
        },
    ],
)
def test_classify_comment_flags_malformed_llm_output(mocker, settings, bad_result):
    mocker.patch("smm.comments.classifier.call_llm", return_value=bad_result)
    decision = classify_comment(settings, _comment("Nice tool!"), post_context=POST_CONTEXT)
    assert decision.classification == Classification.FLAG
    assert decision.reason


@pytest.mark.parametrize("language_value", [None, ""])
def test_classify_comment_falls_back_to_comment_language(mocker, settings, language_value):
    """A missing LLM language uses the known comment language, not a flag."""

    payload = {
        "classification": "reply",
        "confidence": 0.92,
        "reason": "Simple clear thanks.",
    }
    if language_value is not None:
        payload["language"] = language_value
    mocker.patch(
        "smm.comments.classifier.call_llm",
        return_value={"text": json.dumps(payload)},
    )
    decision = classify_comment(
        settings,
        _comment("Gracias, muy útil.", lang="es"),
        post_context=POST_CONTEXT,
    )
    assert decision.classification == Classification.REPLY
    assert decision.language == "es"


def test_classify_comment_allows_simple_non_english(mocker, settings):
    mocker.patch(
        "smm.comments.classifier.call_llm",
        return_value={
            "text": json.dumps(
                {
                    "classification": "reply",
                    "confidence": 0.93,
                    "reason": "Simple clear thanks.",
                    "language": "es",
                }
            )
        },
    )
    decision = classify_comment(settings, _comment("Gracias, muy útil.", lang="es"), post_context=POST_CONTEXT)
    assert decision.classification == Classification.REPLY
    assert decision.language == "es"


def test_classify_comment_deterministic_decisions_have_audit_fields(mocker, settings):
    mocker.patch("smm.comments.classifier.call_llm", return_value=_LLM_REPLY)
    decision = classify_comment(settings, _comment("Buy followers at spam.example"), post_context=POST_CONTEXT)
    assert decision.confidence == 1.0
    assert decision.reason
    assert decision.language == "en"

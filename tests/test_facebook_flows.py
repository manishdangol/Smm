"""Tests for dry-run-aware Facebook post, scan, and reply browser flows.

The fake locators below record actions per selector so the tests can assert the
one rule that matters most: a dry run never performs a final publish/submit
action, while every other UI miss still raises ``SelectorNotFound``.
"""

from __future__ import annotations

import hashlib

import pytest

from smm.browser import selectors as fb
from smm.models import AttentionKind, CommentCandidate, PostDraft


@pytest.fixture
def page(mocker, settings):
    fake = mocker.Mock()
    fake.url = settings.facebook_page_url
    fake.content.return_value = "Welcome to our free AI tools page"
    registry: dict[str, object] = {}

    def locator(selector):
        return registry.setdefault(selector, _locator(mocker))

    fake.locator.side_effect = locator
    fake.registry = registry
    fake.new_locator = lambda **kwargs: _locator(mocker, **kwargs)
    return fake


@pytest.fixture
def session(mocker, page):
    return mocker.Mock(page=page)


@pytest.fixture
def draft():
    return PostDraft(
        text="Free AI tip: try the built-in summarizer this week.",
        topic_hash="topic-1",
        content_hash="content-1",
        source_url="https://example.com/news",
    )


@pytest.fixture
def comment():
    return CommentCandidate(
        text="Thanks, this helped!",
        author="Alice",
        post_url="https://www.facebook.com/testpage/posts/100",
        fingerprint="fp-1",
    )


def _locator(mocker, *, text="", attrs=None, visible=True, hidden_first=False):
    loc = mocker.Mock()
    loc.first = loc
    if not visible:
        loc.wait_for.side_effect = fb.BrowserWaitTimeout("not visible")
    elif hidden_first:
        loc.wait_for.side_effect = [fb.BrowserWaitTimeout("not visible"), None]
    else:
        loc.wait_for.return_value = None
    loc.inner_text.return_value = text
    loc.text_content.return_value = text
    loc.get_attribute.side_effect = lambda name, default=None: (attrs or {}).get(name, default)
    loc.count.return_value = 1
    loc.all.return_value = [loc]
    return loc


def _set_attr(locator, name, value):
    locator.get_attribute.side_effect = lambda key, default=None: (
        value if key == name else default
    )


def _child_locator(mocker):
    registry: dict[str, object] = {}

    def locator(selector):
        return registry.setdefault(selector, _locator(mocker))

    return locator, registry


def _comment_item(mocker, *, text, author="", permalink="", time_text=""):
    item = _locator(mocker, text=text)
    child_locator, registry = _child_locator(mocker)
    item.locator.side_effect = child_locator
    if author:
        child_locator(fb.COMMENT_AUTHOR_CANDIDATES[0]).inner_text.return_value = author
    if permalink:
        _set_attr(child_locator(fb.COMMENT_PERMALINK_CANDIDATES[0]), "href", permalink)
    if time_text:
        child_locator(fb.COMMENT_TIME_CANDIDATES[0]).inner_text.return_value = time_text
        _set_attr(child_locator(fb.COMMENT_TIME_CANDIDATES[0]), "title", time_text)
    return item, registry


def _thread(mocker, *, post_href="", comments=()):
    thread = _locator(mocker)
    child_locator, _registry = _child_locator(mocker)
    thread.locator.side_effect = child_locator
    if post_href:
        _set_attr(child_locator(fb.POST_PERMALINK_CANDIDATES[0]), "href", post_href)
    items = []
    for data in comments:
        item, _ = _comment_item(mocker, **data)
        items.append(item)
    child_locator(fb.COMMENT_ITEM_CANDIDATES[0]).all.return_value = items
    return thread


def test_flow_results_accept_string_statuses_from_job_layer():
    from smm.models import PublishResult, ReplyResult

    assert PublishResult(status="dry_run").status == "dry_run"
    assert ReplyResult(status="dry_run").status == "dry_run"
    assert PublishResult(status="published").status == "published"
    assert ReplyResult(status="replied").status == "replied"


# --- Publish ---------------------------------------------------------------


def test_publish_post_dry_run_does_not_click_publish(mocker, settings, session, page, draft):
    from smm.browser.facebook_posts import publish_post

    settings.dry_run = True

    result = publish_post(session, settings, draft)

    assert result.status == "dry_run"
    assert result.post_url == ""
    assert result.post_id == ""
    composer = page.registry[fb.POST_COMPOSER_CANDIDATES[0]]
    composer.fill.assert_called_once_with(draft.text)
    for selector in fb.POST_SUBMIT_CANDIDATES:
        if selector in page.registry:
            page.registry[selector].click.assert_not_called()
    page.click.assert_not_called()


def test_publish_post_live_clicks_submit_and_captures_permalink(mocker, settings, session, page, draft):
    from smm.browser.facebook_posts import publish_post

    settings.dry_run = False
    submit = _locator(mocker)
    submit.click.side_effect = lambda **kwargs: setattr(
        page, "url", "https://www.facebook.com/testpage/posts/987654?ref=test"
    )
    page.registry[fb.POST_SUBMIT_CANDIDATES[0]] = submit

    result = publish_post(session, settings, draft)

    assert result.status == "published"
    submit.click.assert_called_once()
    assert result.post_id == "987654"
    assert "posts/987654" in result.post_url


def test_publish_post_stops_at_checkpoint_without_public_action(mocker, settings, session, page, draft):
    from smm.browser.facebook_posts import FacebookFlowError, publish_post

    page.url = "https://www.facebook.com/checkpoint/"
    page.content.return_value = "Confirm your identity"

    with pytest.raises(FacebookFlowError) as exc_info:
        publish_post(session, settings, draft)

    assert exc_info.value.attention_kind == AttentionKind.CHECKPOINT
    for selector in fb.POST_SUBMIT_CANDIDATES:
        if selector in page.registry:
            page.registry[selector].click.assert_not_called()
    page.click.assert_not_called()


def test_publish_stops_on_off_page_redirect(settings, session, page, draft):
    from smm.browser.facebook_posts import FacebookFlowError, publish_post

    page.url = "https://www.facebook.com/home.php"
    page.content.return_value = "Welcome to Facebook"

    with pytest.raises(FacebookFlowError) as exc_info:
        publish_post(session, settings, draft)

    assert exc_info.value.attention_kind == AttentionKind.JOB_ERROR
    page.click.assert_not_called()


def test_publish_post_missing_composer_raises_selector_not_found(settings, session, page, draft):
    from smm.browser.facebook_posts import publish_post
    from smm.browser.selectors import SelectorNotFound

    for selector in fb.POST_COMPOSER_CANDIDATES:
        page.registry[selector] = page.new_locator(visible=False)

    with pytest.raises(SelectorNotFound):
        publish_post(session, settings, draft)


def test_publish_post_submit_failure_is_publish_failed(mocker, settings, session, page, draft):
    from smm.browser.facebook_posts import FacebookFlowError, publish_post

    settings.dry_run = False
    submit = _locator(mocker)
    submit.click.side_effect = TimeoutError("submit timed out")
    page.registry[fb.POST_SUBMIT_CANDIDATES[0]] = submit

    with pytest.raises(FacebookFlowError) as exc_info:
        publish_post(session, settings, draft)

    assert exc_info.value.attention_kind == AttentionKind.PUBLISH_FAILED


# --- Reply -----------------------------------------------------------------


def test_reply_to_comment_dry_run_does_not_submit(mocker, settings, session, page, comment):
    from smm.browser.facebook_comments import reply_to_comment

    item, item_registry = _comment_item(mocker, text=comment.text)
    page.locator(fb.COMMENT_ITEM_CANDIDATES[0]).all.return_value = [item]

    result = reply_to_comment(session, settings, comment, "Thanks!")

    assert result.status == "dry_run"
    assert result.reply_url == ""
    item_registry[fb.COMMENT_INPUT_CANDIDATES[0]].fill.assert_called_once_with("Thanks!")
    for selector in fb.COMMENT_SUBMIT_CANDIDATES:
        if selector in item_registry:
            item_registry[selector].click.assert_not_called()
    page.click.assert_not_called()


def test_reply_to_comment_live_submits_and_returns_replied(mocker, settings, session, page, comment):
    from smm.browser.facebook_comments import reply_to_comment

    settings.dry_run = False
    item, item_registry = _comment_item(mocker, text=comment.text)
    page.locator(fb.COMMENT_ITEM_CANDIDATES[0]).all.return_value = [item]

    result = reply_to_comment(session, settings, comment, "Thanks!")

    assert result.status == "replied"
    item_registry[fb.COMMENT_SUBMIT_CANDIDATES[0]].click.assert_called_once()


def test_reply_opens_reply_box_when_input_starts_hidden(mocker, settings, session, page, comment):
    from smm.browser.facebook_comments import reply_to_comment

    item, item_registry = _comment_item(mocker, text=comment.text)
    item_registry[fb.COMMENT_INPUT_CANDIDATES[0]] = _locator(mocker, hidden_first=True)
    page.locator(fb.COMMENT_ITEM_CANDIDATES[0]).all.return_value = [item]

    result = reply_to_comment(session, settings, comment, "Thanks!")

    assert result.status == "dry_run"
    item_registry[fb.COMMENT_REPLY_OPEN_CANDIDATES[0]].click.assert_called_once()


@pytest.mark.parametrize("reply_text", ["", "x" * 501])
def test_reply_rejects_empty_or_overlong_text(settings, session, comment, reply_text):
    from smm.browser.facebook_comments import reply_to_comment

    with pytest.raises(ValueError):
        reply_to_comment(session, settings, comment, reply_text)


def test_reply_stops_on_login_required(mocker, settings, session, page, comment):
    from smm.browser.facebook_comments import FacebookFlowError, reply_to_comment

    page.url = "https://www.facebook.com/login.php"
    page.content.return_value = "Log in to Facebook"

    with pytest.raises(FacebookFlowError) as exc_info:
        reply_to_comment(session, settings, comment, "Thanks!")

    assert exc_info.value.attention_kind == AttentionKind.LOGIN_REQUIRED
    page.click.assert_not_called()


def test_reply_missing_comment_raises_selector_not_found(mocker, settings, session, page, comment):
    from smm.browser.facebook_comments import reply_to_comment
    from smm.browser.selectors import SelectorNotFound

    item, _ = _comment_item(mocker, text="A totally different comment")
    page.locator(fb.COMMENT_ITEM_CANDIDATES[0]).all.return_value = [item]

    with pytest.raises(SelectorNotFound):
        reply_to_comment(session, settings, comment, "Thanks!")


# --- Scan ------------------------------------------------------------------


def test_scan_extracts_comments_and_dedupes(mocker, settings, session, page):
    from smm.browser.facebook_comments import scan_recent_comments

    first = _thread(
        mocker,
        post_href="/testpage/posts/100",
        comments=[
            {
                "text": "Great free tool!",
                "author": "Alice",
                "permalink": "https://www.facebook.com/testpage/posts/100?comment_id=111",
                "time_text": "2026-11-29T10:00:00+00:00",
            },
            {"text": "Nice post", "author": "Bob"},
        ],
    )
    duplicate = _thread(
        mocker,
        post_href="/testpage/posts/100",
        comments=[{"text": "Great free tool!", "author": "Alice"}],
    )
    page.locator(fb.COMMENT_THREAD_CANDIDATES[0]).all.return_value = [first, duplicate]

    found = scan_recent_comments(session, settings)

    assert len(found) == 2
    assert found[0].text == "Great free tool!"
    assert found[0].author == "Alice"
    assert found[0].permalink.endswith("comment_id=111")
    assert "posts/100" in found[0].post_url
    assert all(item.fingerprint for item in found)
    assert found[0].fingerprint != found[1].fingerprint
    assert found[0].seen_at


def test_scan_fingerprint_prefers_comment_id(mocker, settings, session, page):
    from smm.browser.facebook_comments import scan_recent_comments

    first = _thread(
        mocker,
        comments=[
            {
                "text": "Hello",
                "author": "Alice",
                "permalink": "https://www.facebook.com/testpage/posts/100?comment_id=222",
            }
        ],
    )
    page.locator(fb.COMMENT_THREAD_CANDIDATES[0]).all.return_value = [first]

    found = scan_recent_comments(session, settings)

    expected = hashlib.sha256(b"fb-comment:222").hexdigest()
    assert found[0].fingerprint == expected


def test_scan_fallback_fingerprint_is_stable_for_same_comment(mocker, settings, session, page):
    from smm.browser.facebook_comments import scan_recent_comments

    first = _thread(mocker, post_href="/testpage/posts/100", comments=[{"text": "Hello", "author": "Alice"}])
    second = _thread(mocker, post_href="/testpage/posts/100", comments=[{"text": "Hello", "author": "Alice"}])
    page.locator(fb.COMMENT_THREAD_CANDIDATES[0]).all.return_value = [first, second]

    found = scan_recent_comments(session, settings)

    assert len(found) == 1
    assert found[0].fingerprint.startswith("fb:")


def test_scan_respects_recent_post_scan_count(mocker, settings, session, page):
    from smm.browser.facebook_comments import scan_recent_comments

    settings.recent_post_scan_count = 1
    threads = [
        _thread(mocker, comments=[{"text": f"Comment {index}"}]) for index in range(3)
    ]
    page.locator(fb.COMMENT_THREAD_CANDIDATES[0]).all.return_value = threads

    found = scan_recent_comments(session, settings)

    assert [item.text for item in found] == ["Comment 0"]


def test_scan_no_threads_raises_selector_not_found(settings, session, page):
    from smm.browser.facebook_comments import scan_recent_comments
    from smm.browser.selectors import SelectorNotFound

    for selector in fb.COMMENT_THREAD_CANDIDATES:
        page.registry[selector] = page.new_locator(visible=False)

    with pytest.raises(SelectorNotFound):
        scan_recent_comments(session, settings)


def test_scan_stops_on_checkpoint_without_expanding(settings, session, page):
    from smm.browser.facebook_comments import FacebookFlowError, scan_recent_comments

    page.url = "https://www.facebook.com/checkpoint/"
    page.content.return_value = "Security checkpoint"

    with pytest.raises(FacebookFlowError) as exc_info:
        scan_recent_comments(session, settings)

    assert exc_info.value.attention_kind == AttentionKind.CHECKPOINT
    page.click.assert_not_called()

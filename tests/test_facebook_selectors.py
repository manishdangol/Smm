"""Tests for centralized Facebook selectors and browser safety checks."""

from __future__ import annotations

import sys
import types

import pytest

from smm.browser import selectors
from smm.models import AttentionKind


def test_selectors_are_centralized():
    assert hasattr(selectors, "POST_COMPOSER_CANDIDATES")
    assert hasattr(selectors, "COMMENT_THREAD_CANDIDATES")
    assert selectors.POST_COMPOSER_CANDIDATES
    assert selectors.COMMENT_THREAD_CANDIDATES


def test_public_action_selectors_cover_every_submit_control():
    """Dry-run tests use one central set; a new submit control cannot escape it."""

    assert selectors.PUBLIC_ACTION_SELECTORS == frozenset(
        (*selectors.POST_SUBMIT_CANDIDATES, *selectors.COMMENT_SUBMIT_CANDIDATES)
    )
    assert selectors.PUBLIC_ACTION_SELECTORS.isdisjoint(
        {
            selectors.POST_COMPOSER_CANDIDATES[0],
            selectors.COMMENT_INPUT_CANDIDATES[0],
            selectors.COMMENT_REPLY_OPEN_CANDIDATES[0],
        }
    )


def test_role_based_candidates_cover_ui_drift():
    """Role/aria candidates remain available when Facebook changes DOM details."""

    assert 'role=button[name="Create a post"]' in selectors.POST_COMPOSER_OPEN_CANDIDATES
    assert 'role=textbox[name*="Write something"]' in selectors.POST_COMPOSER_CANDIDATES
    assert 'role=button[name="Post"]' in selectors.POST_SUBMIT_CANDIDATES
    assert 'role=textbox[name="Write a comment"]' in selectors.COMMENT_INPUT_CANDIDATES
    assert 'role=button[name="Reply"]' in selectors.COMMENT_REPLY_OPEN_CANDIDATES


def test_page_state_detection_maps_checkpoint(mocker, settings):
    from smm.browser.session import PageState, detect_page_state

    page = mocker.Mock()
    page.url = "https://www.facebook.com/checkpoint/"
    page.content.return_value = "..."
    assert detect_page_state(page, settings) == PageState.CHECKPOINT


@pytest.mark.parametrize(
    ("url", "content", "expected"),
    [
        ("https://www.facebook.com/login.php?next=/testpage", "", "login_required"),
        ("https://www.facebook.com/testpage", "Log in to Facebook", "login_required"),
        ("https://www.facebook.com/testpage", "This Page Isn't Available", "page_missing"),
        ("https://www.facebook.com/testpage", "Enter the security code to continue", "checkpoint"),
        ("https://www.facebook.com/testpage", "Free AI tools for everyone", "ready"),
    ],
)
def test_detect_page_state_cues(mocker, settings, url, content, expected):
    from smm.browser.session import PageState, detect_page_state

    page = mocker.Mock()
    page.url = url
    page.content.return_value = content
    assert detect_page_state(page, settings) == PageState(expected)


def test_captcha_maps_to_checkpoint_with_captcha_attention(mocker, settings):
    from smm.browser.session import PageState, inspect_page_state

    page = mocker.Mock()
    page.url = "https://www.facebook.com/testpage"
    page.content.return_value = "Please complete the CAPTCHA to continue."
    check = inspect_page_state(page, settings)
    assert check.state == PageState.CHECKPOINT
    assert check.attention_kind == AttentionKind.CAPTCHA


def test_admin_issue_maps_to_unknown_with_admin_attention(mocker, settings):
    from smm.browser.session import PageState, inspect_page_state

    page = mocker.Mock()
    page.url = "https://www.facebook.com/testpage"
    page.content.return_value = "Only admins can manage this page."
    check = inspect_page_state(page, settings)
    assert check.state == PageState.UNKNOWN
    assert check.attention_kind == AttentionKind.ADMIN_REQUIRED


def test_first_visible_returns_first_visible_candidate(mocker):
    hidden_one = mocker.Mock()
    hidden_one.first.wait_for.side_effect = selectors.BrowserWaitTimeout("not visible")
    hidden_two = mocker.Mock()
    hidden_two.first.wait_for.side_effect = selectors.BrowserWaitTimeout("not visible")
    visible = mocker.Mock()
    page = mocker.Mock()
    page.locator.side_effect = [hidden_one, hidden_two, visible]

    found = selectors.first_visible(page, ("a", "b", "c"), timeout_ms=300)

    assert found is visible.first
    assert [call.args[0] for call in page.locator.call_args_list] == ["a", "b", "c"]
    for locator in (hidden_one, hidden_two, visible):
        kwargs = locator.first.wait_for.call_args.kwargs
        assert kwargs["state"] == "visible"
        assert 0 < kwargs["timeout"] <= 300


def test_first_visible_raises_specific_error_listing_candidates(mocker):
    locator = mocker.Mock()
    locator.first.wait_for.side_effect = selectors.BrowserWaitTimeout("not visible")
    page = mocker.Mock()
    page.locator.return_value = locator

    with pytest.raises(selectors.SelectorNotFound, match="[AB]"):
        selectors.first_visible(page, ("A", "B"), timeout_ms=20)


def test_first_visible_probes_every_candidate_before_giving_up(mocker):
    """Six slow candidates must not starve the last ones under a 5s budget."""

    candidates = tuple(f"c{i}" for i in range(6))
    locators = {}
    for selector in candidates:
        locator = mocker.Mock()
        locator.first.wait_for.side_effect = selectors.BrowserWaitTimeout("slow")
        locators[selector] = locator
    page = mocker.Mock()
    page.locator.side_effect = lambda selector: locators[selector]

    with pytest.raises(selectors.SelectorNotFound):
        selectors.first_visible(page, candidates, timeout_ms=5_000)

    assert [call.args[0] for call in page.locator.call_args_list[:6]] == list(candidates)
    for selector in candidates:
        assert locators[selector].first.wait_for.call_count >= 1


def test_wait_errors_stays_narrow_without_playwright(monkeypatch):
    monkeypatch.delitem(sys.modules, "playwright", raising=False)
    errors = selectors.wait_errors()
    assert RuntimeError not in errors
    assert Exception not in errors
    assert selectors.BrowserWaitTimeout in errors


def test_launch_browser_uses_persistent_profile_and_closes_cleanly(mocker, settings):
    from smm.browser.session import launch_browser

    manager = mocker.MagicMock()
    starter = mocker.MagicMock()
    starter.start.return_value = manager
    fake_page = mocker.MagicMock()
    fake_context = mocker.MagicMock()
    fake_context.pages = [fake_page]
    manager.chromium.launch_persistent_context.return_value = fake_context
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: starter
    playwright_pkg = types.ModuleType("playwright")
    playwright_pkg.sync_api = sync_api
    mocker.patch.dict(
        sys.modules,
        {"playwright": playwright_pkg, "playwright.sync_api": sync_api},
    )

    session = launch_browser(settings)

    assert session.page is fake_page
    assert session.context is fake_context
    assert session.playwright is manager
    call = manager.chromium.launch_persistent_context.call_args
    assert call.kwargs["user_data_dir"] == str(settings.browser_profile_dir)
    assert call.kwargs["headless"] == settings.browser_headless
    assert call.kwargs["viewport"] == {"width": 1366, "height": 768}
    assert isinstance(call.kwargs["user_agent"], str) and call.kwargs["user_agent"]
    fake_page.set_default_timeout.assert_called_once()
    fake_page.set_default_navigation_timeout.assert_called_once()

    session.close()
    session.close()
    fake_context.close.assert_called_once()
    manager.stop.assert_called_once()


def test_launch_browser_wraps_launch_failures(mocker, settings):
    from smm.browser.session import BrowserSessionError, launch_browser

    manager = mocker.MagicMock()
    starter = mocker.MagicMock()
    starter.start.return_value = manager
    manager.chromium.launch_persistent_context.side_effect = RuntimeError("chromium failed")
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: starter
    playwright_pkg = types.ModuleType("playwright")
    playwright_pkg.sync_api = sync_api
    mocker.patch.dict(
        sys.modules,
        {"playwright": playwright_pkg, "playwright.sync_api": sync_api},
    )

    with pytest.raises(BrowserSessionError, match="chromium failed"):
        launch_browser(settings)
    manager.stop.assert_called_once()


def test_ensure_logged_in_navigates_and_returns_ready(mocker, settings):
    from smm.browser.session import PageState, ensure_logged_in_and_page_access

    page = mocker.Mock()
    page.url = settings.facebook_page_url
    page.content.return_value = "Welcome to our free AI tools page"
    session = mocker.Mock(page=page)

    assert ensure_logged_in_and_page_access(session, settings) == PageState.READY
    page.goto.assert_called_once()
    assert page.goto.call_args.args == (settings.facebook_page_url,)
    assert page.goto.call_args.kwargs["wait_until"] == "domcontentloaded"
    assert page.goto.call_args.kwargs["timeout"] == 15000
    page.click.assert_not_called()
    page.fill.assert_not_called()


def test_ensure_logged_in_stops_on_checkpoint_without_actions(mocker, settings):
    from smm.browser.session import PageState, ensure_logged_in_and_page_access

    page = mocker.Mock()
    page.url = "https://www.facebook.com/checkpoint/"
    page.content.return_value = "Confirm your identity"
    session = mocker.Mock(page=page)

    assert ensure_logged_in_and_page_access(session, settings) == PageState.CHECKPOINT
    page.click.assert_not_called()
    page.fill.assert_not_called()


def test_ensure_logged_in_navigation_timeout_is_unknown(mocker, settings):
    from smm.browser.session import PageState, ensure_logged_in_and_page_access

    page = mocker.Mock()
    page.goto.side_effect = TimeoutError("navigation timed out")
    session = mocker.Mock(page=page)

    assert ensure_logged_in_and_page_access(session, settings) == PageState.UNKNOWN
    page.content.assert_not_called()
    page.click.assert_not_called()


def test_attention_kind_for_state_maps_not_ready_states():
    from smm.browser.session import PageState, attention_kind_for_state

    assert attention_kind_for_state(PageState.READY) is None
    assert attention_kind_for_state(PageState.LOGIN_REQUIRED) == AttentionKind.LOGIN_REQUIRED
    assert attention_kind_for_state(PageState.CHECKPOINT) == AttentionKind.CHECKPOINT
    assert attention_kind_for_state(PageState.PAGE_MISSING) == AttentionKind.PAGE_MISSING
    assert attention_kind_for_state(PageState.UNKNOWN) == AttentionKind.JOB_ERROR


def test_content_read_failure_is_unknown_not_ready(mocker, settings):
    from smm.browser.session import PageState, inspect_page_state

    page = mocker.Mock()
    page.url = settings.facebook_page_url
    page.content.side_effect = selectors.BrowserWaitTimeout("content read timed out")

    check = inspect_page_state(page, settings)
    assert check.state == PageState.UNKNOWN
    assert check.attention_kind == AttentionKind.JOB_ERROR
    assert "content" in check.reason


def test_url_safety_cue_still_wins_when_content_read_fails(mocker, settings):
    from smm.browser.session import PageState, inspect_page_state

    page = mocker.Mock()
    page.url = "https://www.facebook.com/checkpoint/"
    page.content.side_effect = selectors.BrowserWaitTimeout("content read timed out")

    check = inspect_page_state(page, settings)
    assert check.state == PageState.CHECKPOINT
    assert check.attention_kind == AttentionKind.CHECKPOINT


def test_ensure_logged_in_stops_on_off_page_redirect(mocker, settings, caplog):
    from smm.browser.session import PageState, ensure_logged_in_and_page_access

    page = mocker.Mock()
    page.url = "https://www.facebook.com/home.php"
    page.content.return_value = "Welcome to Facebook"
    session = mocker.Mock(page=page)

    assert ensure_logged_in_and_page_access(session, settings) == PageState.UNKNOWN
    assert "home.php" in caplog.text
    page.click.assert_not_called()
    page.fill.assert_not_called()


def test_news_text_mentioning_checkpoint_does_not_trigger_stop(mocker, settings):
    from smm.browser.session import PageState, detect_page_state

    page = mocker.Mock()
    page.url = settings.facebook_page_url
    page.content.return_value = "AI news: model checkpoint and CAPTCHA research explained."

    assert detect_page_state(page, settings) == PageState.READY


def test_bare_captcha_interstitial_fails_closed(mocker, settings):
    from smm.browser.session import PageState, inspect_page_state

    page = mocker.Mock()
    page.url = settings.facebook_page_url
    page.content.return_value = "captcha"

    check = inspect_page_state(page, settings)
    assert check.state == PageState.CHECKPOINT
    assert check.attention_kind == AttentionKind.CAPTCHA


def test_captcha_word_in_normal_content_does_not_trigger_stop(mocker, settings):
    from smm.browser.session import PageState, detect_page_state

    page = mocker.Mock()
    page.url = settings.facebook_page_url
    page.content.return_value = (
        "Our AI guide explains what captcha systems are, how they evolved, "
        "and why accessibility researchers study them."
    )

    assert detect_page_state(page, settings) == PageState.READY


def test_attention_kind_for_check_keeps_specific_reason():
    from smm.browser.session import PageCheck, PageState, attention_kind_for_check

    assert attention_kind_for_check(
        PageCheck(PageState.CHECKPOINT, AttentionKind.CAPTCHA, "CAPTCHA")
    ) == AttentionKind.CAPTCHA
    assert attention_kind_for_check(
        PageCheck(PageState.UNKNOWN, AttentionKind.ADMIN_REQUIRED, "admin")
    ) == AttentionKind.ADMIN_REQUIRED

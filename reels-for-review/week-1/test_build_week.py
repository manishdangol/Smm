"""Tests for the Week 1 reel builder's pure helpers."""
import pytest

from build_week import check_duration, render_card


def test_duration_guard_rejects_out_of_range():
    with pytest.raises(ValueError, match="outside 9-12 s"):
        check_duration(8.5, "too-short")


def test_render_card_maps_semantic_codes_to_html():
    html = render_card(["small:INBOX", "reply:Got it", "typing:3"])
    assert "INBOX" in html
    assert "reply" in html
    assert "typing" in html

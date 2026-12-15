"""Tests for the captcha and humanizer helpers added in P1, P2, and P4."""

import asyncio

import main
from cogs import owo_captcha_solver


def test_should_type_for_skips_hunt_commands():
    for command in ("wh", "wb", "wah 5", "wlb all", "w use 1", "w sell all", "w cash"):
        assert main.should_type_for(command) is False


def test_should_type_for_allows_quest_commands():
    assert main.should_type_for("w hug user") is True
    assert main.should_type_for("owoq") is True


def test_letter_count_from_text():
    assert main.captcha_letter_count_from_text("type the letters: 5") == 5
    assert main.captcha_letter_count_from_text("no number here") == 0


def test_letterword_rejects_bad_image_without_model():
    result = asyncio.run(owo_captcha_solver.solve_letterword(b"not-an-image", 3))
    assert result["ok"] is False
    assert result["text"] == ""
    assert result["reason"] == "image decode failed"


def test_postprocess_rejects_low_confidence():
    boxes = [(10.0, 10.0, 0.9, "a"), (20.0, 10.0, 0.2, "b")]
    result = owo_captcha_solver.postprocess(boxes, 2)
    assert result["ok"] is False
    assert result["text"] == ""


def test_postprocess_sorts_by_x():
    boxes = [(30.0, 10.0, 0.9, "c"), (10.0, 10.0, 0.9, "a"), (20.0, 10.0, 0.9, "b")]
    result = owo_captcha_solver.postprocess(boxes, 3)
    assert result["ok"] is True
    assert result["text"] == "abc"

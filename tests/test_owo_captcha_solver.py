"""Tests for the pure helpers of owo_captcha_solver.

The real ONNX model is never loaded in this file.
"""

import numpy as np
import pytest

from cogs import owo_captcha_solver as solver


class TestPostprocess:
    def test_correct_count(self):
        boxes = [
            (30.0, 20.0, 0.95, "a"),
            (10.0, 20.0, 0.90, "b"),
            (20.0, 20.0, 0.88, "c"),
        ]
        result = solver.postprocess(boxes, 3)
        assert result["ok"] is True
        assert result["reason"] == "ok"
        assert result["count"] == 3
        assert result["text"] == "bca"
        assert result["confidence"] == pytest.approx((0.95 + 0.90 + 0.88) / 3)

    def test_sort_by_x(self):
        boxes = [
            (50.0, 10.0, 0.90, "c"),
            (5.0, 10.0, 0.90, "a"),
            (25.0, 10.0, 0.90, "b"),
        ]
        result = solver.postprocess(boxes, 3)
        assert result["ok"] is True
        assert result["text"] == "abc"

    def test_wrong_count(self):
        boxes = [
            (10.0, 10.0, 0.90, "a"),
            (20.0, 10.0, 0.90, "b"),
        ]
        result = solver.postprocess(boxes, 3)
        assert result["ok"] is False
        assert result["reason"] == "letter count mismatch"
        assert result["count"] == 2
        assert result["text"] == ""

    def test_low_mean_confidence(self):
        boxes = [
            (10.0, 10.0, 0.40, "a"),
            (20.0, 10.0, 0.40, "b"),
            (30.0, 10.0, 0.40, "c"),
        ]
        result = solver.postprocess(boxes, 3)
        assert result["ok"] is False
        assert result["reason"] == "low confidence"
        assert result["count"] == 3
        assert result["confidence"] == pytest.approx(0.40)

    def test_empty_input(self):
        result = solver.postprocess([], 3)
        assert result["ok"] is False
        assert result["reason"] == "no detections"
        assert result["text"] == ""
        assert result["count"] == 0
        assert result["confidence"] == 0.0

    def test_filters_low_conf_and_keeps_top(self):
        boxes = [
            (10.0, 10.0, 0.20, "z"),
            (20.0, 10.0, 0.90, "a"),
            (30.0, 10.0, 0.80, "b"),
            (40.0, 10.0, 0.70, "c"),
            (50.0, 10.0, 0.60, "d"),
        ]
        result = solver.postprocess(boxes, 3)
        assert result["ok"] is True
        assert result["text"] == "abc"
        assert result["count"] == 3
        assert result["confidence"] == pytest.approx(0.80)


class TestLetterbox:
    def test_output_shape(self):
        image = np.zeros((100, 240, 3), dtype=np.uint8)
        out = solver.letterbox(image)
        assert out.shape == (1, 3, 384, 384)
        assert out.dtype == np.float32
        assert out.max() <= 1.0

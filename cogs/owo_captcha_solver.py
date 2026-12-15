# This file is part of owo-dusk.
#
# Copyright (c) 2024-present EchoQuill
#
# The ONNX model in models/best.onnx comes from owo-dusk by EchoQuill.
# Portions of this file are based on code by EchoQuill, licensed under the
# GNU General Public License v3.0 (GPL-3.0).
#
# This file is licensed under the GNU General Public License v3.0 (GPL-3.0).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Solve the OwO letterword image captcha with the owo-dusk ONNX model.

The model is loaded only when a captcha is solved. Importing this module does
not import onnxruntime. The pure helpers are safe to use without the model.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import threading

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

IMG_SIZE = 384
PAD_COLOR = (114, 114, 114)
CLASSES = "abcdefghijklmnopqrstuvwxyz"
CONF_THRESHOLD = 0.3
MIN_MEAN_CONF = 0.5

DEFAULT_MODEL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "best.onnx"
)

_session = None
_input_name = None
_session_path = None
_session_lock = threading.Lock()


def _get_session(model_path: str | None = None):
    """Return a cached InferenceSession. Load the model once per path."""
    global _session, _input_name, _session_path

    path = model_path or DEFAULT_MODEL_PATH
    if _session is not None and _session_path == path:
        return _session

    with _session_lock:
        if _session is None or _session_path != path:
            import onnxruntime

            loaded = onnxruntime.InferenceSession(
                path, providers=["CPUExecutionProvider"]
            )
            _session = loaded
            _input_name = loaded.get_inputs()[0].name
            _session_path = path

    return _session


def letterbox(image, size: int = IMG_SIZE) -> np.ndarray:
    """Resize, pad, normalize, transpose, and batch an image."""
    if isinstance(image, Image.Image):
        img = image.convert("RGB")
    else:
        img = Image.fromarray(np.asarray(image)).convert("RGB")

    width, height = img.size
    scale = min(size / width, size / height)
    new_width = max(1, int(width * scale))
    new_height = max(1, int(height * scale))

    resized = img.resize((new_width, new_height), Image.BILINEAR)
    canvas = Image.new("RGB", (size, size), PAD_COLOR)
    canvas.paste(resized, ((size - new_width) // 2, (size - new_height) // 2))

    array = np.asarray(canvas, dtype=np.float32) / 255.0
    array = np.transpose(array, (2, 0, 1))
    return np.expand_dims(array, axis=0)


def postprocess(
    boxes,
    expected_count: int,
    conf_threshold: float = CONF_THRESHOLD,
    min_mean_conf: float = MIN_MEAN_CONF,
) -> dict:
    """Turn detections into an answer dict, or reject a weak result."""
    kept = [box for box in boxes if float(box[2]) >= conf_threshold]

    if len(kept) > expected_count:
        kept = sorted(kept, key=lambda box: float(box[2]), reverse=True)
        kept = kept[:expected_count]

    kept = sorted(kept, key=lambda box: float(box[0]))
    text = "".join(str(box[3]) for box in kept)
    count = len(kept)
    confidence = float(np.mean([float(box[2]) for box in kept])) if kept else 0.0

    reason = "ok"
    if not kept:
        reason = "no detections"
    elif count != expected_count:
        reason = "letter count mismatch"
    elif confidence < min_mean_conf:
        reason = "low confidence"
    elif not text:
        reason = "empty answer"

    return {
        "text": text if reason == "ok" else "",
        "confidence": confidence,
        "count": count,
        "ok": reason == "ok",
        "reason": reason,
    }


def solve_letterword_sync(
    image_bytes: bytes,
    expected_count: int,
    model_path: str | None = None,
    conf_threshold: float = CONF_THRESHOLD,
    min_mean_conf: float = MIN_MEAN_CONF,
) -> dict:
    """Solve one letterword captcha image. Never log the image source."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as raw:
            image = np.asarray(raw.convert("RGB"))
    except Exception as exc:
        logger.warning("letterword captcha decode failed: %s", exc)
        return {
            "text": "",
            "confidence": 0.0,
            "count": 0,
            "ok": False,
            "reason": "image decode failed",
        }

    prepared = letterbox(image)

    try:
        session = _get_session(model_path)
        outputs = session.run(None, {_input_name: prepared})[0]
    except Exception as exc:
        logger.warning("letterword captcha inference failed: %s", exc)
        return {
            "text": "",
            "confidence": 0.0,
            "count": 0,
            "ok": False,
            "reason": "inference failed",
        }

    raw_detections = outputs[0] if np.asarray(outputs).ndim == 3 else outputs
    boxes = []
    for detection in raw_detections:
        if len(detection) < 6:
            continue
        x1, y1, x2, y2, conf, cls_id = detection[:6]
        index = int(cls_id)
        if index < 0 or index >= len(CLASSES):
            continue
        boxes.append(
            (
                float((x1 + x2) / 2),
                float((y1 + y2) / 2),
                float(conf),
                CLASSES[index],
            )
        )

    result = postprocess(
        boxes,
        expected_count,
        conf_threshold=conf_threshold,
        min_mean_conf=min_mean_conf,
    )
    logger.info(
        "letterword captcha: confidence=%.3f count=%d ok=%s",
        result["confidence"],
        result["count"],
        result["ok"],
    )
    return result


async def solve_letterword(
    image_bytes: bytes,
    expected_count: int,
    model_path: str | None = None,
    conf_threshold: float = CONF_THRESHOLD,
    min_mean_conf: float = MIN_MEAN_CONF,
) -> dict:
    """Run the solver in a worker thread so the event loop stays responsive."""
    return await asyncio.to_thread(
        solve_letterword_sync,
        image_bytes,
        expected_count,
        model_path,
        conf_threshold,
        min_mean_conf,
    )

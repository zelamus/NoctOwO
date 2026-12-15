# This file includes code originally authored by realphandat.
# Source: "phandat-selfbot" (https://github.com/realphandat/phandat-selfbot)
# This file is licensed under the GNU General Public License v3.0 (GPL-3.0).
#
# This project as a whole is also licensed under the GNU General Public License v3.0.

# This file is part of owo-dusk.
#
# Copyright (c) 2024-present EchoQuill
#
# Portions of this file are based on code by EchoQuill, licensed under the
# GNU General Public License v3.0 (GPL-3.0).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.


import asyncio
import glob
import io
import os
import threading

import numpy as np
from PIL import Image

"""
Made with the help of https://github.com/realphandat/phandat-selfbot/blob/main/owo/modules.py
I have recieved permission to use this code snippet.
"""


_CHECKS_CACHE = None
_CHECKS_CACHE_SIG = None
_CHECKS_CACHE_LOCK = threading.Lock()


def _default_corpus_dir():
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "imgs",
        "corpus",
    )


def _checks_signature(check_images):
    sig = []
    for check_image in check_images:
        try:
            st = os.stat(check_image)
            sig.append((check_image, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((check_image, 0, 0))
    return tuple(sig)


def _clear_checks_cache():
    """Clear the cached template checks."""
    global _CHECKS_CACHE
    global _CHECKS_CACHE_SIG
    with _CHECKS_CACHE_LOCK:
        _CHECKS_CACHE = None
        _CHECKS_CACHE_SIG = None


def _load_checks(corpus_dir=None):
    """Load template checks once.

    The function reuses the module cache while file stats stay unchanged.
    The function reloads the templates when a corpus file changes.
    """
    global _CHECKS_CACHE
    global _CHECKS_CACHE_SIG
    if corpus_dir is None:
        corpus_dir = _default_corpus_dir()
    with _CHECKS_CACHE_LOCK:
        check_images = sorted(
            glob.glob(os.path.join(corpus_dir, "**", "*.png"), recursive=True)
        )
        sig = _checks_signature(check_images)
        if _CHECKS_CACHE is not None and sig == _CHECKS_CACHE_SIG:
            return _CHECKS_CACHE
        checks = []
        """
    I tried my best to make these work without folder seperation but uhh failed lol.
     ill think of a way later but hey, it works somehow with folder seperation
        """
        for check_image in check_images:
            with Image.open(check_image) as img:
                rgba = img if img.mode == "RGBA" else img.convert("RGBA")
                checks.append((np.array(rgba), rgba.size, os.path.basename(check_image).split(".")[0]))
        """
    the above is basically the size, img and path (name to be used if matched)
        """
        _CHECKS_CACHE = checks
        _CHECKS_CACHE_SIG = sig
        return checks


def _as_rgba_array(image):
    if isinstance(image, Image.Image):
        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        return np.array(rgba)
    array = np.asarray(image)
    if array.ndim == 2:
        alpha = np.full((*array.shape, 1), 255, dtype=array.dtype)
        return np.concatenate([array[:, :, None], alpha], axis=2)
    if array.shape[2] >= 4:
        return array[:, :, :4]
    if array.shape[2] == 3:
        alpha = np.full((*array.shape[:2], 1), 255, dtype=array.dtype)
        return np.concatenate([array, alpha], axis=2)
    return array


def solveHbCaptchaSync(large_image, checks=None):
    """Match template letters against one large image. This runs in a thread."""
    if isinstance(large_image, (bytes, bytearray)):
        with Image.open(io.BytesIO(bytes(large_image))) as opened:
            large_image = opened.copy()
    if isinstance(large_image, Image.Image) and large_image.mode != "RGBA":
        large_image = large_image.convert("RGBA")
    large_array = _as_rgba_array(large_image)
    if checks is None:
        checks = _load_checks()
    matches = []
    for img, (small_w, small_h), letter in checks:
        small_array = _as_rgba_array(img)
        if small_array.ndim != 3 or small_array.shape[2] < 4:
            continue
        """
        This mask part makes sure transparent part are not compared.
        with this the captcha can be easily solved.
        """
        mask = small_array[:, :, 3] > 0

        for y in range(large_array.shape[0] - small_h + 1):
            for x in range(large_array.shape[1] - small_w + 1):
                segment = large_array[y : y + small_h, x : x + small_w]
                if np.array_equal(segment[mask], small_array[mask]):
                    """
                    prevents matching of letters close with prev matched letters
                    """
                    if not any(
                        (m[0] - small_w < x < m[0] + small_w)
                        and (m[1] - small_h < y < m[1] + small_h)
                        for m in matches
                    ):
                        matches.append(
                            (x, y, letter)
                        )
    matches = sorted(matches, key=lambda tup: tup[0])
    return "".join([i[2] for i in matches])


solveHbCaptcha_sync = solveHbCaptchaSync
solve_sync = solveHbCaptchaSync


async def solveHbCaptcha(captcha_url, session):
    try:
        async with session.get(captcha_url) as resp:
            if resp.status == 200 and "image" in resp.headers.get("Content-Type", ""):
                data = await resp.read()
            else:
                print("Failed to fetch a valid image.")
                return ""

    except Exception as e:
        print(f"Error fetching the captcha image: {e}")
        return ""
    with Image.open(io.BytesIO(data)) as large_image:
        return await asyncio.to_thread(solveHbCaptchaSync, large_image)


async def solve_async(captcha_url, session):
    """Run the sync matcher in a worker thread."""
    return await solveHbCaptcha(captcha_url, session)


async def solveHbCaptchaAsync(captcha_url, session):
    return await solveHbCaptcha(captcha_url, session)

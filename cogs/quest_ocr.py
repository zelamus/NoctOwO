"""Offline glyph-template OCR for OwO quest/checklist row images.

Pure Pillow + numpy. No network, no onnxruntime, no tesseract binary.
Designed for the fixed 360px quest-rows and checklist-rows renders.
"""
import io
import logging
import re
from itertools import pairwise
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

GLYPH = 20
_TEMPLATE_CACHE = {}
_CORPUS_LISTING_CACHE = {}
_CLASS_ORDER_CACHE = {}
DEFAULT_CORPUS_DIR = Path(__file__).resolve().parent.parent / "imgs" / "quest_corpus"

CHECKLIST_LABELS = [
    "Claim your daily",
    "Claim a vote",
    "Send a cookie",
    "Claim a quest",
    "Use 3 Boss Tickets",
    "Find 3 Lootboxes",
    "Find 3 Weapon Crates",
]


def load_image(image_bytes):
    im = Image.open(io.BytesIO(image_bytes))
    if im.mode in ('RGBA', 'LA', 'P'):
        im = im.convert('RGBA')
        bg = Image.new('RGBA', im.size, (24, 24, 28, 255))
        im = Image.alpha_composite(bg, im)
    im = im.convert('RGB')
    w, h = im.size
    longest = max(w, h)
    if longest > 1800:
        s = 1800 / longest
        im = im.resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS)
    return np.asarray(im).astype(np.float32)


def soft_alpha(a):
    """Return (soft ink alpha 0..1, hard mask, V, S). Row-adaptive threshold."""
    V = a.max(axis=2)
    S = a.max(axis=2) - a.min(axis=2)
    H, _W = V.shape
    thr = np.empty(H, dtype=np.float32)
    for y in range(H):
        row = V[y]
        med = np.median(row)
        p97 = np.percentile(row, 97)
        thr[y] = med + max(42.0, 0.40 * (p97 - med))
    sm = thr.copy()
    for y in range(H):
        lo = max(0, y - 2)
        hi = min(H, y + 3)
        sm[y] = np.median(thr[lo:hi])
    soft = np.clip((V - sm[:, None]) / 80.0, 0.0, 1.0)
    soft = np.where(S > 200, soft * 0.5, soft)
    return soft, soft > 0.45, V, S


def find_bands(mask):
    H, W = mask.shape
    crop = min(8, max(0, W // 20))
    counts = mask[:, crop:].sum(axis=1)
    thresh = max(6, int(W * 0.02))
    bands = []
    start = None
    last_ink = -10
    for y in range(H):
        if counts[y] >= thresh:
            if start is None:
                start = y
            last_ink = y
        elif start is not None and y - last_ink > 3:
            bands.append((start, last_ink))
            start = None
    if start is not None:
        bands.append((start, last_ink))
    out = []
    for y0, y1 in bands:
        if y1 - y0 + 1 < 5:
            continue
        if int(mask[y0:y1 + 1].sum()) < 30:
            continue
        out.append((y0, y1))
    return out


def components(mask_sub):
    """8-connected components. Returns list of [x0,y0,x1,y1,ink] band-local."""
    h, w = mask_sub.shape
    lab = np.zeros((h, w), dtype=np.int32)
    parent = [0]
    boxes = {}

    def find(x):
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    nxt = 1
    for y in range(h):
        mrow = mask_sub[y]
        lrow = lab[y]
        prow = lab[y - 1] if y > 0 else None
        for x in range(w):
            if not mrow[x]:
                continue
            neigh = []
            if x > 0 and lrow[x - 1]:
                neigh.append(int(lrow[x - 1]))
            if prow is not None:
                if prow[x]:
                    neigh.append(int(prow[x]))
                if x > 0 and prow[x - 1]:
                    neigh.append(int(prow[x - 1]))
                if x < w - 1 and prow[x + 1]:
                    neigh.append(int(prow[x + 1]))
            if not neigh:
                lrow[x] = nxt
                parent.append(nxt)
                nxt += 1
            else:
                m0 = neigh[0]
                lrow[x] = m0
                for n in neigh:
                    ra, rb = find(m0), find(n)
                    if ra != rb:
                        parent[rb] = ra
    for y in range(h):
        for x in range(w):
            label_id = lab[y, x]
            if label_id:
                r = find(int(label_id))
                b = boxes.get(r)
                if b is None:
                    boxes[r] = [x, y, x, y, 1]
                else:
                    b[0] = min(b[0], x)
                    b[1] = min(b[1], y)
                    b[2] = max(b[2], x)
                    b[3] = max(b[3], y)
                    b[4] += 1
    return sorted(boxes.values(), key=lambda b: (b[0], b[1]))


def clear_strikethrough(mask_sub):
    """Remove long horizontal strike rows inside a band (done checklist rows).

    A strike row holds one ink run far longer than any text stroke.
    Compare against the median row's longest run, not row ink:
    done rows also carry a progress bar, which inflates row ink.
    """
    h, _w = mask_sub.shape
    ink_cols = np.where(mask_sub.any(axis=0))[0]
    if len(ink_cols) == 0:
        return mask_sub
    span = ink_cols.max() - ink_cols.min() + 1
    need = max(24, int(span * 0.30))
    runs = []
    for y in range(h):
        row = mask_sub[y]
        best = 0
        cur = 0
        for v in row:
            cur = cur + 1 if v else 0
            best = max(best, cur)
        runs.append(best)
    med_run = float(np.median(runs)) if runs else 0.0
    out = mask_sub.copy()
    for y, best in enumerate(runs):
        if best >= need and best >= 4.0 * max(1.0, med_run):
            out[y, :] = False
    return out


def merge_vertical(boxes, band_h):
    boxes = [list(b) for b in boxes]
    max_h = band_h * 1.25 + 2
    max_gap = max(2, int(band_h * 0.16))
    changed = True
    while changed:
        changed = False
        for i in range(len(boxes)):
            if changed:
                break
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if a[3] < b[1]:
                    above, below = a, b
                elif b[3] < a[1]:
                    above, below = b, a
                else:
                    continue
                gap = below[1] - above[3] - 1
                if gap > max_gap:
                    continue
                overlap = min(a[2], b[2]) - max(a[0], b[0]) + 1
                if overlap < 0.5 * min(a[2] - a[0] + 1, b[2] - b[0] + 1):
                    continue
                merged = [min(a[0], b[0]), min(a[1], b[1]),
                          max(a[2], b[2]), max(a[3], b[3]), a[4] + b[4]]
                if merged[3] - merged[1] + 1 > max_h:
                    continue
                boxes[i] = merged
                del boxes[j]
                changed = True
                break
    boxes.sort(key=lambda b: (b[0], b[1]))
    return boxes


def split_wide(box, mask_sub, med_w):
    """Split one wide component at column valleys until pieces are glyph-sized."""
    parts = [list(box)]
    guard = 0
    while guard < 12:
        guard += 1
        parts.sort(key=lambda b: -(b[2] - b[0]))
        b = parts[0]
        wdt = b[2] - b[0] + 1
        if wdt <= max(9, int(med_w * 1.8)) or wdt < 8:
            break
        col = mask_sub[b[1]:b[3] + 1, b[0]:b[2] + 1].sum(axis=0)
        lo = max(2, wdt // 5)
        hi = wdt - lo
        if hi <= lo:
            break
        cut = lo + int(np.argmin(col[lo:hi]))
        if col[cut] > 0.45 * max(1, col.max()):
            break
        left = [b[0], b[1], b[0] + cut - 1, b[3], b[4]]
        right = [b[0] + cut, b[1], b[2], b[3], b[4]]
        for part in (left, right):
            submask = mask_sub[part[1]:part[3] + 1, part[0]:part[2] + 1]
            cols = np.where(submask.any(axis=0))[0]
            if len(cols):
                x_off, y_off = part[0], part[1]
                part[0] = x_off + int(cols.min())
                part[2] = x_off + int(cols.max())
                rows = np.where(submask.any(axis=1))[0]
                part[1] = y_off + int(rows.min())
                part[3] = y_off + int(rows.max())
        parts[0] = left
        parts.append(right)
    parts.sort(key=lambda b: b[0])
    return parts


def normalize_glyph(bitmap):
    """Binarize a glyph crop, trim to ink, pad, and resize to 20x20.

    Returns (unit vector, aspect ratio w/h of the trimmed ink).
    Trimming removes border bleed. Padding preserves the ink gap
    around narrow glyphs like 'i'. Aspect is returned so the caller
    can gate templates on shape.
    """
    h, w = bitmap.shape
    if h == 0 or w == 0:
        return np.zeros(GLYPH * GLYPH, dtype=np.float32), 1.0
    if bitmap.dtype == bool:
        binary = bitmap.astype(np.uint8) * 255
    else:
        binary = (bitmap > 0.45).astype(np.uint8) * 255
    ys, xs = np.where(binary > 0)
    if len(xs) == 0:
        return np.zeros(GLYPH * GLYPH, dtype=np.float32), 1.0
    crop = binary[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    ch, cw = crop.shape
    ar = cw / float(ch)
    scale = 18.0 / max(cw, ch)
    nw = max(1, round(cw * scale))
    nh = max(1, round(ch * scale))
    resized = np.asarray(
        Image.fromarray(crop, 'L').resize((nw, nh), Image.NEAREST))
    canvas = np.zeros((GLYPH, GLYPH), dtype=np.uint8)
    y0 = (GLYPH - nh) // 2
    x0 = (GLYPH - nw) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = resized
    v = canvas.astype(np.float32).ravel() / 255.0
    n = np.linalg.norm(v)
    return (v / n if n > 0 else v), ar


def hue_label(pixels_rgb):
    """Dominant saturated hue bucket name for an icon crop, or 'none'."""
    if len(pixels_rgb) == 0:
        return 'none'
    arr = np.asarray(pixels_rgb, dtype=np.float32)
    mx = arr.max(axis=1)
    mn = arr.min(axis=1)
    sat = mx - mn
    sel = arr[sat > 70]
    if len(sel) < 8:
        return 'gray'
    mean = sel.mean(axis=0)
    r, g, b = mean
    if r >= g and r >= b:
        return 'orange' if g > 0.45 * r else 'red'
    if g >= r and g >= b:
        return 'green'
    if b >= r and b >= g:
        return 'purple' if r > 0.35 * b else 'blue'
    return 'gray'


def band_soft(v, y0, y1):
    """Per-band soft ink and mask. Text is the brightest cluster in the band."""
    sub_v = v[y0:y1 + 1]
    bg = float(np.median(sub_v))
    p99 = float(np.percentile(sub_v, 99))
    thr = bg + max(38.0, 0.52 * (p99 - bg))
    soft = np.clip((sub_v - thr) / 70.0, 0.0, 1.0)
    mask = soft > 0.30
    text_ink = int(mask[:, :int(mask.shape[1] * 0.55)].sum())
    if text_ink < 60:
        thr2 = bg + max(26.0, 0.34 * (p99 - bg))
        soft2 = np.clip((sub_v - thr2) / 70.0, 0.0, 1.0)
        mask2 = soft2 > 0.30
        if int(mask2.sum()) > int(mask.sum()):
            soft, mask = soft2, mask2
    return soft, mask


def _split_slab(slab, mask_sub):
    """Split a wide merged-text slab via column valleys.

    Struck-through done rows join every glyph into one component.
    Split at ink valleys (columns with at most 35% of the median
    column ink) down to glyph width. Returns boxes in band coords.
    """
    x0, y0, x1, y1 = slab[0], slab[1], slab[2], slab[3]
    hgt = y1 - y0 + 1
    slab_mask = mask_sub[y0:y1 + 1, x0:x1 + 1]
    col = slab_mask.sum(axis=0).astype(float)
    med = float(np.median(col)) if len(col) else 0.0
    thresh = max(2.0, 0.55 * med)
    cuts = []
    run = 0
    run_start = None
    for x in range(len(col)):
        if col[x] <= thresh:
            if run_start is None:
                run_start = x
            run += 1
        else:
            if run >= 1 and run_start is not None:
                cuts.append((run_start, x - 1))
            run = 0
            run_start = None
    if run >= 1 and run_start is not None:
        cuts.append((run_start, len(col) - 1))
    edges = [0]
    for _a, b in cuts:
        edges.append(b + 1)
    edges.append(len(col))
    pieces = []
    for i in range(len(edges) - 1):
        s, e = edges[i], edges[i + 1] - 1
        if e < s:
            continue
        sub_m = slab_mask[:, s:e + 1]
        ys, xs = np.where(sub_m)
        if len(xs) == 0:
            continue
        pieces.append([x0 + s + int(xs.min()), y0 + int(ys.min()),
                       x0 + s + int(xs.max()), y0 + int(ys.max()),
                       int(sub_m.sum())])
    merged_pieces = []
    for p in pieces:
        pw = p[2] - p[0] + 1
        if merged_pieces and pw < 4:
            prev = merged_pieces[-1]
            prev[2] = p[2]
            prev[3] = max(prev[3], p[3])
            prev[4] += p[4]
        else:
            merged_pieces.append(list(p))
    out = []
    for p in merged_pieces:
        ph = p[3] - p[1] + 1
        pw = p[2] - p[0] + 1
        fill = p[4] / float(max(1, pw * ph))
        if p[4] < 10 or (ph < 0.45 * hgt and fill > 0.5):
            continue
        out.append(p)
    return out


def band_glyphs(soft_sub, mask_sub, width, band_h):
    """Raw glyph boxes for one band after structural cleanup (no classification)."""
    sub = clear_strikethrough(mask_sub)
    boxes = components(sub)
    boxes = merge_vertical(boxes, band_h)
    slabs = []
    rest_boxes = []
    for b in boxes:
        wdt = b[2] - b[0] + 1
        hgt = b[3] - b[1] + 1
        fill = b[4] / float(max(1, wdt * hgt))
        if wdt >= 40 and fill < 0.55 and hgt < band_h:
            slabs.append(b)
        else:
            rest_boxes.append(b)
    if slabs:
        new_boxes = list(rest_boxes)
        for slab in slabs:
            pieces = _split_slab(slab, sub)
            if len(pieces) >= 3:
                new_boxes.extend(pieces)
            else:
                new_boxes.append(slab)
        boxes = merge_vertical(
            sorted(new_boxes, key=lambda b: (b[0], b[1])), band_h)
    absorbed = set()
    for i, b in enumerate(boxes):
        bw = b[2] - b[0] + 1
        bh = b[3] - b[1] + 1
        if b[4] >= 16 or bw > 3 or bh > 3:
            continue
        best_j, best_d = None, None
        for j, c in enumerate(boxes):
            if i == j or j in absorbed:
                continue
            dx = max(c[0] - b[2], b[0] - c[2], 0)
            dy = max(c[1] - b[3], b[1] - c[3], 0)
            d = max(dx, dy)
            if best_d is None or d < best_d:
                best_d, best_j = d, j
        if best_j is not None and best_d <= 3:
            c = boxes[best_j]
            c[0], c[1] = min(c[0], b[0]), min(c[1], b[1])
            c[2], c[3] = max(c[2], b[2]), max(c[3], b[3])
            c[4] += b[4]
            absorbed.add(i)
    boxes = [b for i, b in enumerate(boxes) if i not in absorbed]
    box_ids = {id(b): i for i, b in enumerate(boxes)}
    prelim_icons = set()
    for idx, b in enumerate(boxes):
        wdt = b[2] - b[0] + 1
        hgt = b[3] - b[1] + 1
        fill = b[4] / float(max(1, wdt * hgt))
        if (fill > 0.80 and wdt >= 14 and hgt >= 8 and wdt > 3.0 * max(1, hgt)) or (wdt >= int(width * 0.30) and hgt <= max(10, int(band_h * 0.45)) and wdt >= 40) or (wdt >= 9 and hgt <= 3 and fill > 0.6):
            prelim_icons.add(idx)
    kept = []
    for b in boxes:
        wdt = b[2] - b[0] + 1
        hgt = b[3] - b[1] + 1
        if b[4] < 4:
            continue
        if b[0] <= 3 and wdt <= max(6, int(width * 0.03)):
            continue
        if wdt >= int(width * 0.55):
            continue
        kept.append(b)
    if not kept:
        return kept
    kept_ids = {id(b) for b in kept}
    glyph_pool = [b for i, b in enumerate(boxes) if i not in prelim_icons and id(b) in kept_ids]
    core_all = [b for b in glyph_pool if b[4] >= 8] or glyph_pool
    heights = [b[3] - b[1] + 1 for b in core_all]
    med_h0 = float(np.median(heights))
    glyphs = [b for b in core_all if (b[3] - b[1] + 1) >= 0.6 * med_h0] or core_all
    widths = [b[2] - b[0] + 1 for b in glyphs]
    med_w = float(np.median(widths))
    med_w_hi = float(np.percentile(widths, 75)) if widths else med_w
    med_h = float(np.median([b[3] - b[1] + 1 for b in glyphs]))
    med_top = float(np.median([b[1] for b in glyphs]))
    med_bottom = float(np.median([b[3] for b in glyphs]))
    icon_ref = 0.0
    prelim_sizes = sorted(
        ((boxes[i][2] - boxes[i][0] + 1) * (boxes[i][3] - boxes[i][1] + 1)
         for i in prelim_icons),
        reverse=True)
    if len(prelim_sizes) >= 2:
        icon_ref = float(prelim_sizes[1])
    elif prelim_sizes:
        icon_ref = float(prelim_sizes[0])
    elif kept:
        icon_ref = float(max((b[2] - b[0] + 1) * (b[3] - b[1] + 1) for b in kept))
    out = []
    icon_boxes = []
    for b in kept:
        wdt = b[2] - b[0] + 1
        hgt = b[3] - b[1] + 1
        fill = b[4] / float(max(1, wdt * hgt))
        is_icon = False
        orig_idx = box_ids.get(id(b), -1)
        compact = fill > 0.72 and wdt >= 9
        area = float(wdt * hgt)
        cx = (b[0] + b[2]) / 2.0
        if (cx < 0.12 * width and area >= 120 and hgt >= 12) or (compact and wdt > med_w * 2.6 and hgt > med_h * 1.15) or (wdt > med_w * 2.6 and hgt > med_h * 1.6 and area >= 0.45 * icon_ref) or (fill > 0.85 and wdt >= 10 and wdt > med_w_hi * 1.55) or (orig_idx in prelim_icons and hgt >= 8 and wdt >= 12):
            is_icon = True
        if is_icon:
            icon_boxes.append(b)
        out.append([*list(b), is_icon, False])
    for b in out:
        if b[5]:
            continue
        cx = (b[0] + b[2]) / 2.0
        cy = (b[1] + b[3]) / 2.0
        b_area = float((b[2] - b[0] + 1) * (b[3] - b[1] + 1))
        for ib in icon_boxes:
            ib_area = float((ib[2] - ib[0] + 1) * (ib[3] - ib[1] + 1))
            if b_area > 0.25 * ib_area:
                continue
            if ib[0] <= cx <= ib[2] and ib[1] <= cy <= ib[3]:
                b[5] = True
                break
    final = []
    for b in out:
        if b[5]:
            final.append(b)
            continue
        parts = split_wide(b[:5], sub, med_w_hi)
        for p in parts:
            hgt = p[3] - p[1] + 1
            junk = False
            if p[3] < med_bottom - max(3.0, 0.4 * med_h) and hgt < 0.6 * med_h:
                junk = True
            if (p[1] > med_top + max(3.0, 0.5 * med_h) and hgt < 0.6 * med_h
                    and (p[2] - p[0] + 1) >= 0.8 * med_w):
                junk = True
            final.append([*list(p), False, junk])
    final.sort(key=lambda b: b[0])
    return final


def analyze(image_bytes):
    """Segment an image into bands of raw glyph boxes.

    Returns dict with soft/mask/S arrays and band box lists (global coords).
    Used by the corpus builder and by classify().
    """
    a = load_image(image_bytes)
    soft, mask, V, S = soft_alpha(a)
    raw_bands = []
    for (y0, y1) in find_bands(mask):
        bsoft, bmask = band_soft(V, y0, y1)
        boxes = band_glyphs(bsoft, bmask, a.shape[1], y1 - y0 + 1)
        gboxes = [b for b in boxes if not b[5] and not b[6]]
        if len(gboxes) < 1:
            continue
        struck = int(clear_strikethrough(bmask).sum()) < int(bmask.sum())
        raw_bands.append({'y0': y0, 'y1': y1, 'boxes': boxes,
                          'soft': bsoft, 'mask': bmask, 'struck': struck})
    return {'a': a, 'soft': soft, 'mask': mask, 'S': S, 'bands': raw_bands}


def _corpus_listing(d):
    """Return cached corpus paths and file signature for one directory.

    One scandir pass builds the signature from each file name, mtime
    in nanoseconds, and size. An in-place rewrite changes the file
    mtime even when the directory mtime stays unchanged.
    """
    try:
        entries = sorted(d.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    signature = []
    paths = []
    for entry in entries:
        if entry.suffix != '.png':
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        paths.append(entry)
        signature.append((entry.name, st.st_mtime_ns, st.st_size))
    signature = tuple(signature)
    paths = tuple(paths)
    cached = _CORPUS_LISTING_CACHE.get(str(d))
    if cached is not None and cached[0] == signature:
        return cached[1], signature
    _CORPUS_LISTING_CACHE[str(d)] = (signature, paths)
    return paths, signature


def _template_cache_key(corpus_dir):
    """Key templates by resolved corpus path and file signature."""
    d = Path(corpus_dir).resolve()
    paths, signature = _corpus_listing(d)
    return (str(d), signature, paths)


def load_templates(corpus_dir):
    d = Path(corpus_dir).resolve()
    paths, signature = _corpus_listing(d)
    key = (str(d), signature, paths)
    if key in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[key]
    templates = {}
    for p in paths:
        stem = p.stem
        try:
            cp = int(stem.split('_')[0].replace('U+', ''), 16)
            ch = chr(cp)
        except Exception as e:
            log.debug("quest_ocr: skip template %s: %s", p, e)
            continue
        try:
            bmp = np.asarray(Image.open(p).convert('L')).astype(np.float32) / 255.0
        except Exception as e:
            log.debug("quest_ocr: skip template %s: %s", p, e)
            continue
        v, ar = normalize_glyph(bmp)
        templates.setdefault(ch, []).append((v, ar))
    _TEMPLATE_CACHE[key] = templates
    return templates


def _sorted_template_classes(templates):
    """Return the cached class order for one template key set."""
    cache_key = tuple(templates.keys())
    cached = _CLASS_ORDER_CACHE.get(cache_key)
    if cached is not None:
        return cached
    ordered = sorted(
        templates.keys(),
        key=lambda c: (0 if c.islower() else 1 if c.isdigit() else 2, c),
    )
    if len(_CLASS_ORDER_CACHE) >= 16:
        _CLASS_ORDER_CACHE.clear()
    _CLASS_ORDER_CACHE[cache_key] = ordered
    return ordered


def classify_glyph(bitmap, templates):
    """Classify one glyph bitmap.

    Hard aspect gate first (stretch normalization erases width, so a
    narrow 'i' can tie a wide 'm'). Class score is the best cosine,
    then average of the two following templates of the same class.
    The vote across templates resists single poisoned templates.
    """
    v, ar = normalize_glyph(bitmap)
    lo = ar / 1.28
    hi = ar * 1.28

    def _score(apply_gate):
        best_ch, best_score = None, -2.0
        for ch in _sorted_template_classes(templates):
            vs = templates[ch]
            sims = []
            for tvec, tar in vs:
                if apply_gate and (tar < lo or tar > hi):
                    continue
                sims.append(float(np.dot(v, tvec)))
            if not sims:
                continue
            sims.sort(reverse=True)
            top = sims[:3]
            class_score = 0.6 * sims[0] + 0.4 * (sum(top) / len(top))
            if class_score > best_score:
                best_score, best_ch = class_score, ch
        return best_ch, best_score

    best_ch, best_score = _score(True)
    if best_ch is None and templates:
        best_ch, best_score = _score(False)
    return best_ch, best_score


_PHRASE_FIXES = [
    ('You can claim a new quest!', 'You can claim a new quest!'),
    ('Free a slot to receive it', 'Free a slot to receive it'),
    ('Completion rewards', 'Completion rewards'),
]


def _edit_distance(a, b):
    la, lb = len(a), len(b)
    if abs(la - lb) > 3:
        return 99
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (0 if ca == cb else 1)))
        prev = cur
    return prev[lb]


def fix_vocabulary(text):
    """Repair known OwO quest/checklist words within edit distance 2.

    Whole-phrase matches run first. Token repair only touches tokens
    of length >= 3 that are not already dictionary words.
    """
    text = text.replace("'", "")
    low = text.lower()
    for bad, good in _PHRASE_FIXES:
        if low == bad.lower() or _edit_distance(low, bad.lower()) <= 3:
            return good
    vocab = [
        'battle', 'receive', 'prayers', 'prayer', 'manually', 'hunt', 'claim',
        'daily', 'vote', 'send', 'cookie', 'quest', 'your', 'your', 'complete',
        'completion', 'rewards', 'reward', 'action', 'from', 'friend', 'gamble',
        'coins', 'owos', 'curse', 'defeat', 'bosses', 'earn', 'experience',
        'lootboxes', 'weapon', 'crates', 'crate', 'lootbox', 'tickets', 'boss',
        'find', 'free', 'slot', 'new', 'can', 'you', 'a', 'an', 'the', 'use',
        'say', 'owo', 'hug', 'pat', 'slap', 'kiss', 'punch', 'highfive',
        'cuddle', 'boop', 'tickle', 'completed', 'claiming',
    ]
    vocab_set = {w.lower() for w in vocab}
    parts = text.split(' ')
    out = []
    for tok in parts:
        core = tok.strip('.,!?:')
        if len(core) < 3 or core.lower() in vocab_set:
            out.append(tok)
            continue
        best, best_d = None, 99
        for w in sorted(vocab_set):
            if abs(len(w) - len(core)) > 2:
                continue
            d = _edit_distance(core.lower(), w)
            if d < best_d or (d == best_d and (best is None or w < best)):
                best_d, best = d, w
        if best and best_d <= 2:
            lead = tok[:len(tok) - len(tok.lstrip('.,!?:'))]
            trail = tok[len(lead) + len(core):]
            fixed = best.capitalize() if tok[:1].isupper() else best
            out.append(lead + fixed + trail)
        else:
            out.append(tok)
    return ' '.join(out)


def fix_digit_context(text):
    """Fix letter/digit confusions inside fraction and reward tokens."""
    out = []
    n = len(text)
    for i, ch in enumerate(text):
        prev = text[i - 1] if i > 0 else ''
        nxt = text[i + 1] if i + 1 < n else ''
        digit_ctx = prev.isdigit() or nxt.isdigit() or prev == '+' or nxt == '/'
        fixed = ch
        if digit_ctx:
            if ch in 'Oo':
                fixed = '0'
            elif ch in 'lI|':
                fixed = '1'
            elif ch == 'S':
                fixed = '5'
            elif ch == 'B':
                fixed = '8'
        out.append(fixed)
    return ''.join(out)


def _split_pill_bitmap(bitmap, templates):
    _h, w = bitmap.shape
    col = bitmap.sum(axis=0)
    runs = []
    run_start = None
    for x in range(w):
        if col[x] <= 1:
            if run_start is None:
                run_start = x
        elif run_start is not None:
            runs.append((run_start, x - 1))
            run_start = None
    if run_start is not None:
        runs.append((run_start, w - 1))
    candidates = [
        (a, b) for a, b in runs
        if b - a + 1 >= 2 and a >= 2 and b < w - 2
    ]
    if not candidates:
        return None
    _a, b = max(candidates, key=lambda r: (r[1] - r[0], -abs((r[0] + r[1]) / 2 - w / 2)))
    cut = b + 1
    left_ch, left_score = classify_glyph(bitmap[:, :cut], templates)
    right_ch, right_score = classify_glyph(bitmap[:, cut:], templates)
    if left_ch is None or right_ch is None:
        return None
    if left_score < 0.5 or right_score < 0.5:
        return None
    return [(left_ch, left_score, cut), (right_ch, right_score, w - cut)]


def _has_completed_badge(a, band):
    y0, y1 = band['y0'], band['y1']
    width = a.shape[1]
    x0 = int(width * 0.60)
    region = a[y0:y1 + 1, x0:]
    values = region.max(axis=2)
    bg = float(np.median(values))
    mask = values > bg + 55.0
    if int(mask.sum()) < 40:
        return False
    comps = components(mask)
    for slab in comps:
        sw = slab[2] - slab[0] + 1
        sh = slab[3] - slab[1] + 1
        if sw < 60 or sh < 12:
            continue
        enclosed = 0
        for other in comps:
            if other is slab:
                continue
            cx = (other[0] + other[2]) / 2.0
            cy = (other[1] + other[3]) / 2.0
            if slab[0] < cx < slab[2] and slab[1] < cy < slab[3]:
                enclosed += 1
        if enclosed >= 4:
            return True
    return False


def ocr_image(image_bytes, corpus_dir=None):
    """OCR one quest/checklist image.

    Returns list of row dicts: {top, left, text, icons, pills, y0, y1}
    Rows are text segments in reading order (top, then left). Each pill
    is {'amount': int, 'icon': hue-name}. Returns [] on any failure.
    """
    if corpus_dir is None:
        corpus_dir = DEFAULT_CORPUS_DIR
    templates = load_templates(corpus_dir)
    if not templates:
        return []
    try:
        data = analyze(image_bytes)
    except Exception:
        return []
    soft = data['soft']
    W = soft.shape[1]
    rows = []
    for band in data['bands']:
        y0, y1 = band['y0'], band['y1']
        tokens = []
        for b in band['boxes']:
            x0, by0, x1, by1, _ink, is_icon, is_junk = b
            gy0, gy1 = y0 + by0, y0 + by1
            crop_rgb = data['a'][gy0:gy1 + 1, x0:x1 + 1].reshape(-1, 3)
            hue = hue_label(crop_rgb)
            if is_icon:
                tokens.append({'x0': x0, 'x1': x1, 'char': None, 'score': 0.0, 'hue': hue})
                continue
            if is_junk:
                tokens.append({'x0': x0, 'x1': x1, 'char': None, 'score': 0.0, 'hue': hue, 'glyph': True})
                continue
            bitmap = band['mask'][by0:by1 + 1, x0:x1 + 1]
            ch, score = classify_glyph(bitmap, templates)
            if (ch is None or score < 0.60) and x0 >= int(W * 0.62) and x1 - x0 + 1 >= 10:
                split = _split_pill_bitmap(bitmap, templates)
                if split:
                    offset = x0
                    for sch, ssc, sw in split:
                        tokens.append({'x0': offset, 'x1': offset + sw - 1, 'char': sch, 'score': ssc, 'hue': hue, 'glyph': True})
                        offset += sw
                    continue
            if ch is None or score < 0.60:
                tokens.append({'x0': x0, 'x1': x1, 'char': None, 'score': score, 'hue': hue, 'glyph': True})
                continue
            tokens.append({'x0': x0, 'x1': x1, 'char': ch, 'score': score, 'hue': hue, 'glyph': True})
        tokens.sort(key=lambda t: t['x0'])
        text_tokens = [t for t in tokens if t['char']]
        if not text_tokens:
            continue
        med_w = float(np.median([t['x1'] - t['x0'] + 1 for t in text_tokens]))
        seg_break = max(24.0, W * 0.14)
        segments = []
        cur = [tokens[0]]
        for prev, tok in pairwise(tokens):
            gap = tok['x0'] - prev['x1'] - 1
            if gap > seg_break:
                segments.append(cur)
                cur = [tok]
            else:
                cur.append(tok)
        segments.append(cur)
        for seg in segments:
            chars = []
            seg_tokens = [t for t in seg if t['char']]
            if not seg_tokens:
                continue
            prev_end = None
            for tok in seg:
                if prev_end is not None and tok['char']:
                    gap = tok['x0'] - prev_end - 1
                    if gap > max(3.0, med_w * 0.55):
                        chars.append(' ')
                if tok['char']:
                    chars.append(tok['char'])
                    prev_end = tok['x1']
                elif tok.get('glyph'):
                    prev_end = tok['x1']
            text = fix_vocabulary(fix_digit_context(''.join(chars)).strip())
            if not text:
                continue
            icons = [t for t in seg if not t['char']]
            pills = []
            for idx, tok in enumerate(seg):
                if tok['char'] != '+':
                    continue
                digits = []
                for nxt in seg[idx + 1:]:
                    if nxt['char'] is None:
                        if nxt.get('glyph'):
                            break
                        continue
                    if nxt['char'] == '+':
                        break
                    c = nxt['char']
                    if c == ',' and digits:
                        continue
                    if c.isdigit():
                        digits.append(c)
                    elif c in 'Oo':
                        digits.append('0')
                    elif c in 'lI|':
                        digits.append('1')
                    elif c == 'S':
                        digits.append('5')
                    elif c == 'B':
                        digits.append('8')
                    else:
                        break
                if not digits:
                    continue
                hue = 'unknown'
                for prev_tok in reversed(seg[:idx]):
                    if prev_tok['hue'] not in (None, 'gray', 'none'):
                        hue = prev_tok['hue']
                        break
                pills.append({'amount': int(''.join(digits)), 'icon': hue})
            rows.append({
                'top': float((y0 + y1) / 2.0),
                'left': float(seg_tokens[0]['x0']),
                'text': text,
                'icons': [{'x0': t['x0'], 'hue': t['hue']} for t in icons],
                'pills': pills,
                'struck': bool(band.get('struck')),
                'completed': False,
                'y0': y0, 'y1': y1,
            })
        has_words = any(len([t for t in seg if t['char']]) >= 3 for seg in segments)
        has_plus = any(t['char'] == '+' for t in tokens)
        if has_words and not has_plus and _has_completed_badge(data['a'], band):
            rows.append({
                'top': float((y0 + y1) / 2.0) + 0.1,
                'left': float(int(W * 0.60)),
                'text': 'COMPLETED',
                'icons': [],
                'pills': [],
                'struck': False,
                'completed': True,
                'y0': y0, 'y1': y1,
            })
    rows.sort(key=lambda r: (r['top'], r['left']))
    return rows


ocr_image_bytes = ocr_image


def rows_to_text(rows):
    return '\n'.join(r['text'] for r in rows)


def checklist_items_from_rows(rows):
    """Map right-side fraction rows to the fixed checklist labels.

    The checklist labels never change. Only the progress fraction on
    the right side of each row changes. Pair each fraction with the
    label whose band shares its y0. A missing fraction leaves its
    label out and never shifts later labels.
    """
    band_ys = sorted({int(r.get('y0', 0)) for r in rows})
    if len(band_ys) != len(CHECKLIST_LABELS):
        return []
    frac_by_y0 = {}
    for r in rows:
        text = str(r.get('text', '')).strip()
        m = re.search(r'(\d{1,7})\s*/\s*(\d{1,7})\s*$', text)
        if not m:
            continue
        frac_by_y0.setdefault(int(r.get('y0', 0)), (int(m.group(1)), int(m.group(2))))
    items = []
    for label, y0 in zip(CHECKLIST_LABELS, band_ys, strict=False):
        if y0 not in frac_by_y0:
            continue
        current, total = frac_by_y0[y0]
        items.append((label, current, total, current >= total))
    return items

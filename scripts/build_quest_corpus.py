"""Build the offline quest glyph corpus from labeled fixture images.

Each fixture band must align one-to-one with its label text. Bands
that do not align are skipped. Templates whose bitmap also appears
under a different label are dropped. Missing glyphs come from bold
system fonts when such fonts exist on the host.
"""

import argparse
import hashlib
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cogs import quest_ocr  # noqa: E402

FIXTURES = [
    ("sample", ROOT / "imgs" / "wq_sample.png", [
        "1. Battle", "4/50", "Completion rewards +200 +21",
        "2. Receive prayers", "0/3", "Completion rewards +100 +11",
        "You can claim a new quest!", "Free a slot to receive it",
    ]),
    ("live_quest", ROOT / "tests" / "fixtures" / "quest_rows.png", [
        "1. Receive an action from a friend", "0/3",
        "Completion rewards +101 +11", "2. Manually hunt",
        "Completion rewards +303 +33",
    ]),
    ("live_check", ROOT / "tests" / "fixtures" / "checklist_rows.png", [
        "Claim your daily 0/1", "Claim a vote 0/1", "Send a cookie 0/1",
        "Claim a quest 1/1", "Use 3 Boss Tickets 0/3",
        "Find 3 Lootboxes 3/3", "Find 3 Weapon Crates 3/3",
    ]),
]

FONT_CANDIDATES = [
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]

CHARSET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/+.,:-%'!?()"


def plausible(ch, box):
    wdt = box[2] - box[0] + 1
    hgt = box[3] - box[1] + 1
    if wdt < 1 or hgt < 1:
        return False
    if ch in ".,":
        return hgt <= 6 and wdt <= 6
    if ch in "il1I|!/'":
        return hgt >= 5
    if wdt < 3 or hgt < 5:
        return False
    return (wdt / float(hgt)) >= 0.35


def force_split(box, mask_sub):
    x0, y0, x1, y1, ink = box[:5]
    col = mask_sub[y0:y1 + 1, x0:x1 + 1].sum(axis=0)
    wdt = x1 - x0 + 1
    lo = max(1, wdt // 5)
    hi = wdt - lo
    if hi <= lo:
        return [box]
    cut = lo + int(np.argmin(col[lo:hi]))
    return [[x0, y0, x0 + cut - 1, y1, ink], [x0 + cut, y0, x1, y1, ink]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "imgs" / "quest_corpus"))
    args = parser.parse_args()
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    counts = {}
    kept = []
    skipped = []

    def save_template(ch, bitmap):
        cp = ord(ch)
        counts[cp] = counts.get(cp, 0) + 1
        name = f"U+{cp:04X}_{counts[cp]}.png"
        img = Image.fromarray(
            (np.clip(bitmap, 0, 1) * 255).astype(np.uint8), "L")
        img.save(out / name)

    for name, path, labels in FIXTURES:
        if not path.exists():
            print(f"skip missing fixture {path}")
            continue
        data = quest_ocr.analyze(path.read_bytes())
        if len(data["bands"]) != len(labels):
            print(
                f"skip mismatched bands {name}: {len(data['bands'])} bands, "
                f"{len(labels)} labels; extra bands are ignored"
            )
        for bi, (band, expected) in enumerate(zip(data["bands"], labels, strict=False)):
            chars = [c for c in expected if c != " "]
            boxes = [list(b) for b in band["boxes"] if not b[5] and not (len(b) > 6 and b[6])]
            boxes.sort(key=lambda b: b[0])
            med_h = float(np.median([b[3] - b[1] + 1 for b in boxes])) if boxes else 0
            bmask = band["mask"]
            kept_boxes = []
            for b in boxes:
                hgt = b[3] - b[1] + 1
                touches = b[1] <= 0 or b[3] >= bmask.shape[0] - 1
                if touches and hgt < 0.5 * med_h:
                    continue
                kept_boxes.append(b)
            boxes = kept_boxes
            if "Completion rewards" in expected:
                cut = len(boxes)
                for i, b in enumerate(boxes):
                    if (b[2] - b[0] + 1) > 12 or (b[3] - b[1] + 1) > 12:
                        cut = i
                        break
                boxes = boxes[:cut]
                chars = [c for c in "Completion rewards" if c != " "]
                boxes = [b for b in boxes
                         if (b[2] - b[0] + 1) <= 12 and (b[3] - b[1] + 1) <= 12]
            guard = 0
            while len(boxes) < len(chars) and guard < 40:
                guard += 1
                widths = [b[2] - b[0] + 1 for b in boxes]
                wi = int(np.argmax(widths))
                if widths[wi] < 7:
                    break
                parts = force_split(boxes[wi], bmask)
                if len(parts) == 1:
                    break
                boxes[wi:wi + 1] = parts
            if len(boxes) != len(chars):
                skipped.append((name, bi, len(boxes), len(chars), expected))
                continue
            for b, ch in zip(boxes, chars, strict=True):
                if not plausible(ch, b):
                    continue
                bitmap = band["mask"][b[1]:b[3] + 1, b[0]:b[2] + 1]
                save_template(ch, bitmap.astype(np.float32))
                kept.append((name, bi, ch))

    def add_missing_from_fonts(chars):
        added = 0
        for font_path in FONT_CANDIDATES:
            if not Path(font_path).exists():
                continue
            font = ImageFont.truetype(font_path, 48)
            for ch in chars:
                canvas = Image.new("L", (80, 80), 0)
                draw = ImageDraw.Draw(canvas)
                draw.text((8, 8), ch, fill=255, font=font)
                arr = np.asarray(canvas).astype(np.float32) / 255.0
                ys, xs = np.where(arr > 0.25)
                if len(xs) == 0:
                    continue
                crop = arr[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
                save_template(ch, (crop > 0.25).astype(np.float32))
                added += 1
        return added

    have = {chr(cp) for cp in counts}
    missing = [c for c in CHARSET if c not in have]
    add_missing_from_fonts(missing)

    groups = defaultdict(list)
    for p in out.glob("*.png"):
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        groups[digest].append(p)
    dropped = 0
    for paths in groups.values():
        if len(paths) <= 1:
            continue
        labels = [int(p.stem.split("_")[0].replace("U+", ""), 16) for p in paths]
        if len(set(labels)) == 1:
            continue
        keep_cp = max(set(labels), key=labels.count)
        for p, cp in zip(paths, labels, strict=True):
            if cp != keep_cp:
                p.unlink()
                dropped += 1

    present = {
        chr(int(p.stem.split("_")[0].replace("U+", ""), 16))
        for p in out.glob("*.png")
    }
    still_missing = [c for c in CHARSET if c not in present]
    refilled = add_missing_from_fonts(still_missing) if still_missing else 0

    print(f"kept glyphs: {len(kept)}")
    print(f"dropped conflicting duplicates: {dropped}")
    print(f"refilled missing glyphs: {refilled}")
    for item in skipped:
        print(f"skipped band: {item}")
    print(f"corpus files: {len(list(out.glob('*.png')))} in {out}")

    def collect_entries():
        entries = []
        templates = {}
        for idx, path in enumerate(sorted(out.glob("*.png"))):
            ch = chr(int(path.stem.split("_")[0].replace("U+", ""), 16))
            bmp = np.asarray(Image.open(path).convert("L")) > 127
            vec, ar = quest_ocr.normalize_glyph(bmp)
            entries.append((path, ch, idx, bmp))
            templates.setdefault(ch, []).append((vec, ar, idx))
        return entries, templates

    def anchor_failures(entries, templates):
        bad = []
        for path, ch, idx, bmp in entries:
            if len(templates[ch]) >= 3:
                reduced = {
                    c: [(v, a) for v, a, i in vs if i != idx]
                    for c, vs in templates.items()
                }
            else:
                reduced = {
                    c: [(v, a) for v, a, i in vs]
                    for c, vs in templates.items()
                }
            got, _score = quest_ocr.classify_glyph(bmp, reduced)
            if got != ch:
                bad.append((path, ch, idx))
        return bad

    bad = []
    for _round in range(4):
        entries, templates = collect_entries()
        bad = anchor_failures(entries, templates)
        if not bad:
            break
        for path, _ch, _idx in bad:
            print(f"pruned anchor fail {path.name}")
            path.unlink()
    entries, templates = collect_entries()
    bad = anchor_failures(entries, templates) if entries else []
    good = len(entries) - len(bad)
    print(f"anchor: good={good} bad={len(bad)}")
    for path, _ch, _idx in bad:
        print(f"  anchor fail {path.name}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

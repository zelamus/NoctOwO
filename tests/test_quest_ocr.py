"""Tests for the offline quest/checklist glyph OCR engine."""

from pathlib import Path

from cogs import quest_ocr
from cogs.autoquest import _parse_quests_from_rows, quest_rows
from core import config
from main import _checklist_items_from_text, parse_wcl_ocr_items

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "imgs" / "wq_sample.png"
LIVE_QUEST = ROOT / "tests" / "fixtures" / "quest_rows.png"
LIVE_CHECKLIST = ROOT / "tests" / "fixtures" / "checklist_rows.png"


def _rows(path):
    return quest_ocr.ocr_image(path.read_bytes())


class TestOfflineQuestImage:
    """Native quest-rows renders parse end to end without network."""

    def test_sample_image_quests_and_rewards(self):
        quests = _parse_quests_from_rows(_rows(SAMPLE), positional=True)
        assert [(q.index, q.text, q.current, q.target) for q in quests] == [
            (1, "Battle", 4, 50),
            (2, "Receive prayers", 0, 3),
        ]
        assert quests[0].rewards == [
            {"amount": 200, "icon": "purple"},
            {"amount": 21, "icon": "orange"},
        ]
        assert quests[1].rewards == [
            {"amount": 100, "icon": "purple"},
            {"amount": 11, "icon": "orange"},
        ]
        rows = quest_rows(quests)
        assert rows[0]["rewards"][0]["amount"] == 200
        assert rows[1]["rewards"][1]["icon"] == "orange"

    def test_live_quest_image(self):
        quests = _parse_quests_from_rows(_rows(LIVE_QUEST), positional=True)
        assert len(quests) == 2
        assert "Receive an action" in quests[0].text
        assert (quests[0].current, quests[0].target) == (0, 3)
        assert [r["amount"] for r in quests[0].rewards] == [101, 11]
        assert "Manually hunt" in quests[1].text
        assert quests[1].completed is True
        assert quests[1].rewards == [
            {"amount": 303, "icon": "purple"},
            {"amount": 33, "icon": "orange"},
        ]

    def test_active_quest_without_progress_or_badge_is_dropped(self):
        rows = [
            {"top": 0, "left": 0, "text": "1. Say owo"},
            {"top": 1, "left": 0, "text": "Completion rewards +200 +21"},
        ]
        assert _parse_quests_from_rows(rows, positional=True) == []

    def test_completed_badge_keeps_quest(self):
        rows = [
            {"top": 0, "left": 0, "text": "2. Manually hunt"},
            {"top": 1, "left": 200, "text": "COMPLETED", "completed": True},
            {"top": 2, "left": 0, "text": "Completion rewards +303 +33"},
        ]
        quests = _parse_quests_from_rows(rows, positional=True)
        assert len(quests) == 1
        assert quests[0].completed is True
        assert [r["amount"] for r in quests[0].rewards] == [303, 33]

    def test_rewards_from_text_rows_without_pills(self):
        rows = [
            {"top": 0, "left": 0, "text": "1. Battle"},
            {"top": 1, "left": 0, "text": "4/50"},
            {"top": 2, "left": 0, "text": "Completion rewards +200 +21"},
        ]
        quests = _parse_quests_from_rows(rows, positional=True)
        assert quests[0].rewards == [
            {"amount": 200, "icon": "unknown"},
            {"amount": 21, "icon": "unknown"},
        ]


class TestOfflineChecklistImage:
    """Native checklist-rows renders parse into WCL items."""

    def test_live_checklist_items(self):
        rows = _rows(LIVE_CHECKLIST)
        assert any(r.get("struck") for r in rows)
        items = quest_ocr.checklist_items_from_rows(rows)
        assert items == [
            ("Claim your daily", 0, 1, False),
            ("Claim a vote", 0, 1, False),
            ("Send a cookie", 0, 1, False),
            ("Claim a quest", 1, 1, True),
            ("Use 3 Boss Tickets", 0, 3, False),
            ("Find 3 Lootboxes", 3, 3, True),
            ("Find 3 Weapon Crates", 3, 3, True),
        ]
        parsed = parse_wcl_ocr_items(quest_ocr.rows_to_text(rows))
        assert any("lootboxes" in label.lower() for label, _c, _t, _d in parsed)

    def test_missing_fraction_does_not_shift_labels(self):
        rows = []
        fractions = ["0/1", None, "0/1", "1/1", "0/3", "3/3", "3/3"]
        for i, frac in enumerate(fractions):
            y0 = i * 10
            rows.append({"top": y0, "left": 0, "text": "row", "y0": y0})
            if frac is not None:
                rows.append({"top": y0, "left": 300, "text": frac, "y0": y0})
        items = quest_ocr.checklist_items_from_rows(rows)
        assert items == [
            ("Claim your daily", 0, 1, False),
            ("Send a cookie", 0, 1, False),
            ("Claim a quest", 1, 1, True),
            ("Use 3 Boss Tickets", 0, 3, False),
            ("Find 3 Lootboxes", 3, 3, True),
            ("Find 3 Weapon Crates", 3, 3, True),
        ]

    def test_same_line_label_and_fraction(self):
        items = parse_wcl_ocr_items("Claim your daily 0/1\nClaim a vote\n0/1")
        assert items == [
            ("Claim your daily", 0, 1, False),
            ("Claim a vote", 0, 1, False),
        ]


def test_checklist_items_from_text_parses_commas_and_done_lines():
    text = "⬛ Catch 1,000/2,000 fish\n✅ Quest done\nChecklist reset soon"
    rows = _checklist_items_from_text(text)
    assert len(rows) == 2
    assert rows[0]["current"] == 1000
    assert rows[0]["total"] == 2000
    assert rows[0]["done"] is False
    assert "1000" not in rows[0]["label"]
    assert "2000" not in rows[0]["label"]
    assert "/" not in rows[0]["label"]
    assert rows[1]["done"] is True
    assert rows[1]["current"] is None
    assert rows[1]["total"] is None


class TestOfflineEngineGuards:
    """Bad input and config guards for the offline engine."""

    def test_garbage_bytes_return_no_rows(self):
        assert quest_ocr.ocr_image(b"not an image") == []

    def test_missing_corpus_returns_no_rows(self):
        assert quest_ocr.ocr_image(SAMPLE.read_bytes(), ROOT / "no-such-dir") == []

    def test_corpus_covers_charset(self):
        templates = quest_ocr.load_templates(quest_ocr.DEFAULT_CORPUS_DIR)
        charset = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/+.,:-%'!?()"
        missing = [c for c in charset if c not in templates]
        assert missing == []

    def test_every_template_classifies_as_its_label(self):
        import numpy as np
        from PIL import Image

        entries = []
        templates = {}
        for idx, path in enumerate(sorted(quest_ocr.DEFAULT_CORPUS_DIR.glob("*.png"))):
            label = chr(int(path.stem.split("_")[0].replace("U+", ""), 16))
            bitmap = np.asarray(Image.open(path).convert("L")) > 127
            vec, ar = quest_ocr.normalize_glyph(bitmap)
            entries.append((path, label, idx, bitmap))
            templates.setdefault(label, []).append((vec, ar, idx))
        bad = []
        for path, label, idx, bitmap in entries:
            if len(templates[label]) >= 3:
                reduced = {
                    c: [(v, a) for v, a, i in vs if i != idx]
                    for c, vs in templates.items()
                }
            else:
                reduced = {
                    c: [(v, a) for v, a, i in vs]
                    for c, vs in templates.items()
                }
            got, _score = quest_ocr.classify_glyph(bitmap, reduced)
            if got != label:
                bad.append(path.name)
        assert bad == []

    def test_template_cache_invalidates_on_file_change(self, tmp_path):
        import os

        import numpy as np
        from PIL import Image

        corpus = tmp_path / "corpus"
        corpus.mkdir()
        path = corpus / "U+0061_1.png"

        def write_vertical():
            arr = np.zeros((20, 20), dtype=np.uint8)
            arr[:, 9:11] = 255
            Image.fromarray(arr).save(path)

        def write_horizontal():
            arr = np.zeros((20, 20), dtype=np.uint8)
            arr[9:11, :] = 255
            Image.fromarray(arr).save(path)

        write_vertical()
        first = quest_ocr.load_templates(corpus)
        first_vec = first["a"][0][0].copy()
        write_horizontal()
        st = path.stat()
        os.utime(path, (st.st_atime + 5, st.st_mtime + 5))
        second = quest_ocr.load_templates(corpus)

        assert second is not first
        assert not np.allclose(first_vec, second["a"][0][0])

    def test_classify_falls_back_when_gate_excludes_every_template(self):
        import numpy as np

        templates = {"a": [(np.ones(400, dtype=np.float32) / 20.0, 10.0)]}
        bitmap = np.ones((20, 2), dtype=bool)

        ch, score = quest_ocr.classify_glyph(bitmap, templates)

        assert ch == "a"
        assert score > -2.0

    def test_no_ocr_config_fields_remain(self):
        paths = {f["path"] for f in config.FIELDS}
        leftover = [p for p in paths if p.startswith("ocr.") or p == "quests.ocr_preprocess"]
        assert leftover == []

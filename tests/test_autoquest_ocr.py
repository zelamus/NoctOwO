"""Tests for the autoquest OCR parsing pipeline."""

from cogs.autoquest import Quest, _parse_quests_from_rows


class TestParseQuestsFromRows:
    """Tests for _parse_quests_from_rows (the core engine)."""

    def test_merged_slot_title_row(self):
        """Slot and title on same row, fraction on next — both parsed correctly."""
        rows = [
            {"top": 0, "left": 0, "text": "1. Battle"},
            {"top": 1, "left": 0, "text": "4/50"},
            {"top": 2, "left": 0, "text": "2. Receive prayers"},
            {"top": 3, "left": 0, "text": "0/3"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert len(quests) == 2

        assert quests[0].index == 1
        assert quests[0].text == "Battle"
        assert quests[0].current == 4
        assert quests[0].target == 50

        assert quests[1].index == 2
        assert quests[1].text == "Receive prayers"
        assert quests[1].current == 0
        assert quests[1].target == 3

    def test_single_row_title_and_fraction(self):
        """Title and fraction on the same row — one quest, correct progress."""
        rows = [
            {"top": 0, "left": 0, "text": "2. Receive prayers 0/3"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert len(quests) == 1

        q = quests[0]
        assert q.index == 2
        assert q.text == "Receive prayers"
        assert q.current == 0
        assert q.target == 3

    def test_noise_only_returns_empty(self):
        """Rows containing only noise (banner, rewards, footer) return []."""
        rows = [
            {"top": 0, "left": 0, "text": "You can claim a new quest!"},
            {"top": 1, "left": 0, "text": "+200"},
            {"top": 2, "left": 0, "text": "Completion rewards"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert quests == []

    def test_order_zip_association(self):
        """Column-grouped reading order (fractions in slot order) — order-zip binds correctly."""
        rows = [
            {"top": 10, "left": 0, "text": "1. Battle"},
            {"top": 20, "left": 0, "text": "2. Receive prayers"},
            {"top": 30, "left": 0, "text": "4/50"},
            {"top": 40, "left": 0, "text": "0/3"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert len(quests) == 2

        q1 = quests[0]
        assert q1.index == 1
        assert q1.text == "Battle"
        assert q1.current == 4
        assert q1.target == 50

        q2 = quests[1]
        assert q2.index == 2
        assert q2.text == "Receive prayers"
        assert q2.current == 0
        assert q2.target == 3

    def test_order_zip_respects_slot_order_not_target_size(self):
        """Regression: slot order is unrelated to target size. A later slot with
        a bigger target must NOT steal an earlier slot's fraction."""
        rows = [
            {"top": 10, "left": 0, "text": "1. Receive prayers"},
            {"top": 20, "left": 0, "text": "0/3"},
            {"top": 30, "left": 0, "text": "2. Battle"},
            {"top": 40, "left": 0, "text": "10/50"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert len(quests) == 2

        q1 = quests[0]
        assert q1.index == 1
        assert q1.text == "Receive prayers"
        assert q1.current == 0
        assert q1.target == 3

        q2 = quests[1]
        assert q2.index == 2
        assert q2.text == "Battle"
        assert q2.current == 10
        assert q2.target == 50

    def test_nearest_slot_above_fallback(self):
        """Fewer fractions than quests — bind the fraction to the nearest slot above."""
        rows = [
            {"top": 10, "left": 0, "text": "1. Battle"},
            {"top": 15, "left": 0, "text": "4/50"},
            {"top": 20, "left": 0, "text": "2. Receive prayers"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert len(quests) == 2

        q1 = quests[0]
        assert q1.index == 1
        assert q1.text == "Battle"
        assert q1.current == 4
        assert q1.target == 50

        q2 = quests[1]
        assert q2.index == 2
        assert q2.text == "Receive prayers"
        assert q2.current == 0
        assert q2.target == 0

    def test_slot_regex_allows_space_before_dot(self):
        """The slot marker can split into two words — '2 . Receive prayers' still parses."""
        rows = [
            {"top": 0, "left": 0, "text": "2 . Receive prayers"},
            {"top": 1, "left": 0, "text": "0 / 3"},
        ]
        quests = _parse_quests_from_rows(rows)
        assert len(quests) == 1
        assert quests[0].index == 2
        assert quests[0].text == "Receive prayers"
        assert quests[0].current == 0
        assert quests[0].target == 3


class TestParseQuestsPositional:
    """Positional mode: rows with real coordinates (overlay path)."""

    REAL_GEOMETRY_ROWS = (
        {"top": 32.0, "left": 0.0, "text": "Battle"},
        {"top": 86.0, "left": 0.0, "text": "4 / 50"},
        {"top": 142.0, "left": 0.0, "text": "Completion rewards + 200 + 21"},
        {"top": 237.0, "left": 0.0, "text": "2 . Receive prayers"},
        {"top": 298.0, "left": 0.0, "text": "0 / 3"},
        {"top": 352.0, "left": 0.0, "text": "Completion rewards + 100 + 11"},
        {"top": 442.0, "left": 0.0, "text": "You can claim a new quest !"},
        {"top": 480.0, "left": 0.0, "text": "Free a slot to receive it"},
    )

    def test_band_association(self):
        """Real quest-rows geometry: fraction binds to the title row above it."""
        quests = _parse_quests_from_rows(self.REAL_GEOMETRY_ROWS, positional=True)
        assert len(quests) == 2

        q1 = quests[0]
        assert q1.index == 1
        assert q1.text == "Battle"
        assert q1.current == 4
        assert q1.target == 50

        q2 = quests[1]
        assert q2.index == 2
        assert q2.text == "Receive prayers"
        assert q2.current == 0
        assert q2.target == 3

    def test_missing_slot_markers(self):
        """OCR drops both slot markers — indices fall back to 1, 2 in row order."""
        rows = [
            {"top": 32.0, "left": 0.0, "text": "Battle"},
            {"top": 86.0, "left": 0.0, "text": "4 / 50"},
            {"top": 237.0, "left": 0.0, "text": "Receive prayers"},
            {"top": 298.0, "left": 0.0, "text": "0 / 3"},
        ]
        quests = _parse_quests_from_rows(rows, positional=True)
        assert len(quests) == 2
        assert [q.index for q in quests] == [1, 2]
        assert quests[0].text == "Battle"
        assert quests[0].current == 4
        assert quests[0].target == 50
        assert quests[1].text == "Receive prayers"
        assert quests[1].current == 0
        assert quests[1].target == 3

    def test_drops_quest_without_progress(self):
        """A title row with no fraction (OCR missed it) is dropped, not kept at 0/0."""
        rows = [
            {"top": 10.0, "left": 0.0, "text": "1. Battle"},
            {"top": 20.0, "left": 0.0, "text": "2. Receive prayers"},
        ]
        assert _parse_quests_from_rows(rows, positional=True) == []


class TestQuestKindShortTitles:
    """Tests for the short-title kind rules added to Quest.kind."""

    def test_quest_kind_short_battle(self):
        """Quest with text 'Battle' returns 'battle_passive'."""
        q = Quest(1, "Battle", 4, 50)
        assert q.kind == "battle_passive"

    def test_quest_kind_short_hunt(self):
        """Quest with text 'Hunt' returns 'hunt_passive'."""
        q = Quest(1, "Hunt", 0, 10)
        assert q.kind == "hunt_passive"

    def test_quest_kind_gain_xp(self):
        assert Quest(1, "Gain 100 XP", 0, 100).kind == "xp"
        assert Quest(1, "Gain experience from hunting", 0, 100).kind == "xp"

    def test_quest_kind_manual_passive_variants(self):
        assert Quest(1, "Hunt manually", 0, 10).kind == "hunt_passive"
        assert Quest(1, "Manually hunting", 0, 10).kind == "hunt_passive"
        assert Quest(1, "Battle manually", 0, 10).kind == "battle_passive"
        assert Quest(1, "Manually battling", 0, 10).kind == "battle_passive"

"""Smoke test — verify pytest + import paths work."""


from core import shared_state


class TestSmoke:
    def test_import_shared_state(self):
        """shared_state module imports without error."""
        assert shared_state is not None

    def test_import_dashboard_cog(self):
        """Dashboard cog class imports without error."""
        from cogs.dashboard import Dashboard
        assert Dashboard is not None

    def test_botstatus_defaults(self):
        """BotStatus default values match expectations."""
        bs = shared_state.BotStatus()
        assert bs.cycle == 0
        assert bs.cash_balance is None
        assert bs.lootboxes == 0
        assert bs.crates == 0
        assert bs.boss_tickets == 0
        assert bs.star_gems_mode is False
        assert bs.star_gem_active is False
        assert bs.loop_paused is False
        assert bs.lootboxes_found_wcl == 0
        assert bs.crates_found_wcl == 0
        assert bs.autohunt_running is False
        assert bs.autohunt_deadline is None
        assert isinstance(bs.active_gems, set)
        assert isinstance(bs.activity_log, list)

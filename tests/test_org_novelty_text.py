"""P-57 step 17: the Driver's World text and the dashboard's World tile show both novelty lines and the supply left."""

from __future__ import annotations

from test_org_novelty_sittings import NoveltyCase

from core import dashboard_pages
from core.exams import world_text


class NoveltyTextTests(NoveltyCase):
    def test_world_text_names_new_kinds_dialects_and_supply_left(self) -> None:
        self.all_met()
        self.book.open_exam(2)
        self.book.grade_pending()
        text = world_text(self.paths, admissible=True)
        self.assertIn("novelty, new kinds", text)
        self.assertIn("novelty, dialects (last 30)", text)
        self.assertIn("dialect items left to set", text)

    def test_the_world_tile_shows_the_dialects_line_and_supply(self) -> None:
        page = "".join(str(value) for value in vars(dashboard_pages).values() if isinstance(value, str))
        self.assertIn("Novelty, new kinds", page)
        self.assertIn("Novelty, dialects", page)
        self.assertIn("supply_left", page)

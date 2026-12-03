"""P-46: the living pixel creature, the first card on Home. One creature per install, for life: its species (one of five)
and its name (a stem and an ending) are picked once by the core with `secrets`, kept in state/creature.json and carried
by /api/status. The Home script draws it as pixel art that moves like a GIF (one timer), grows over a long curve of
steps and phases from the wake count, and shows what it is doing from the status the page already polls. P-47 stretches
the curve to wake 50,000 and gives every phase past adult a layer of its own. P-48 draws it on a 64 by 64 pixel canvas
with a procedural sprite engine: seven body forms per species, a loop per activity, a lineage the core picks once at
the adult phase from the urge mix of every wake, and a one-off moment when it evolves.
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from org_helpers import FakeFence, FakeSandbox, ScriptedClient, fast_settings, make_project, make_runner, temp_dir
from test_org_dashboard import DashboardCase, write_history
from test_org_dashboard_journal import NODE_PAGE_STUB, page_scripts, run_page_scripts
from test_org_dashboard_owner import OwnerCase

from core.creature import ADULT_NEED, ENDINGS, SENTINEL_RUN, STEMS, creature_status, decide_lineage, load_creature
from core.creature_art import ACTIVITIES, DOING, DREAM_LOOPS, FORMS, IDLE_LOOPS, LINEAGES, PHASES, SPECIES, URGE_FIRST
from core.dashboard import build_status
from core.dashboard_pages import JOURNAL_PAGE, PAGE, SETTINGS_PAGE
from core.install import setup
from core.loops import BUILTIN_LOOPS
from core.pores import SCHEMAS as LENT_SCHEMAS
from core.runner import Runner
from core.settings import OPTION_SPECS, Paths
from core.tools import CHAT_TOOLS, MAIN_TOOLS
from core.wake import ChatThread

LOG = "organism.creature"
REFLEX_URGES = ("BIRTH", "HEAL-REPAIR", "OWNER", "PRUNE", "TIDY")  # core.vitals.select_reflex
LENT_BY_PERMISSION = ("browser", "rea")  # core.pores offers these two when the owner allows them
DAMAGED_FILES = (
    b"", b"{not json", b"[]", b"null", b'"blob"',
    json.dumps({"species": "dragon", "name": "Logitling", "born": 1.0}).encode(),
    json.dumps({"species": "blob", "born": 1.0}).encode(),
    json.dumps({"species": "blob", "name": "", "born": 1.0}).encode(),
    json.dumps({"species": "blob", "name": 7, "born": 1.0}).encode(),
    json.dumps({"species": "blob", "name": "Logitling", "born": "yesterday"}).encode(),
    json.dumps({"species": "blob", "name": "Logitling", "born": True}).encode(),
    json.dumps({"species": "blob", "name": "x" * 500, "born": 1.0}).encode(),
)
OLD_CREATURE = {"species": "owl", "name": "Neuronoo", "born": 1700000000.0}


def first_option(options: Sequence[str]) -> str:
    return options[0]


def last_option(options: Sequence[str]) -> str:
    return options[-1]


def new_runner_over(paths: Paths) -> Runner:
    """A new Runner, so a new Organism, over the folder an earlier one lived in."""
    return Runner(paths, fast_settings(paths), FakeSandbox(paths.root, paths.body), FakeFence(),
                  client_factory=lambda model, stop: ScriptedClient())


def wakes(mix: dict[str, int], revert_every: int = 5, **extra: object) -> list[dict[str, object]]:
    """History rows: mix[urge] wakes of each urge, interleaved, every revert_every-th one reverted (0: none)."""
    urges = [urge for urge, count in mix.items() for _ in range(count)]
    urges = urges[::2] + urges[1::2]
    return [{"wake": number, "urge": urge, "verdict": "REVERTED" if revert_every and number % revert_every == 0 else "KEPT", **extra}
            for number, urge in enumerate(urges, start=1)]


def adult_progress() -> list[dict[str, object]]:
    """A chart history whose newest wake reaches the adult phase."""
    return [{"wake": int(ADULT_NEED) + 1}]


class CreaturePickTests(unittest.TestCase):
    def test_the_pick_is_made_once_and_every_later_read_returns_it(self) -> None:
        paths = Paths(temp_dir(self))
        first = load_creature(paths)
        self.assertIn(first["species"], SPECIES)
        self.assertTrue(any(first["name"] == stem + ending for stem in STEMS for ending in ENDINGS), first["name"])
        self.assertIsInstance(first["born"], float)
        self.assertEqual(paths.creature, paths.state / "creature.json")
        self.assertEqual(json.loads(paths.creature.read_text(encoding="utf-8")), first)
        self.assertEqual(load_creature(paths, choose=last_option, clock=lambda: 5.0), first, "the random source is not asked again")

    def test_a_new_organism_over_the_same_folder_has_the_same_creature(self) -> None:
        runner = make_runner(self, ScriptedClient())
        first = build_status(runner.org, ChatThread(runner.org.paths.chat, 5))["creature"]
        again = new_runner_over(runner.org.paths)
        self.assertIsNot(again.org, runner.org)
        self.assertEqual(build_status(again.org, ChatThread(again.org.paths.chat, 5))["creature"], first)
        self.assertEqual(load_creature(again.org.paths), {key: first[key] for key in ("species", "name", "born")})

    def test_two_fresh_state_folders_can_differ(self) -> None:
        first = load_creature(Paths(temp_dir(self)), choose=first_option)
        last = load_creature(Paths(temp_dir(self)), choose=last_option)
        self.assertEqual((first["species"], first["name"]), (SPECIES[0], STEMS[0] + ENDINGS[0]))
        self.assertEqual((last["species"], last["name"]), (SPECIES[-1], STEMS[-1] + ENDINGS[-1]))
        picks = {(creature["species"], creature["name"]) for creature in (load_creature(Paths(temp_dir(self))) for _ in range(12))}
        self.assertGreater(len(picks), 1, "twelve real picks all alike: the pick is not random")

    def test_the_parts_are_enough_and_the_species_are_five(self) -> None:
        self.assertEqual(len(SPECIES), 5)
        for parts in (STEMS, ENDINGS):
            self.assertGreaterEqual(len(parts), 10)
            self.assertEqual(len(set(parts)), len(parts))
            self.assertTrue(all(part.isalpha() and part.isascii() for part in parts))
        self.assertTrue(all(stem[0].isupper() for stem in STEMS))

    def test_a_damaged_file_is_replaced_and_the_error_names_the_file(self) -> None:
        for damaged in DAMAGED_FILES:
            paths = Paths(temp_dir(self))
            paths.state.mkdir(parents=True)
            paths.creature.write_bytes(damaged)
            with self.assertLogs(LOG, level="ERROR") as logged:
                creature = load_creature(paths, choose=first_option, clock=lambda: 9.0)
            self.assertIn("creature.json", "\n".join(logged.output), damaged)
            self.assertEqual(creature, {"species": SPECIES[0], "name": STEMS[0] + ENDINGS[0], "born": 9.0}, damaged)
            self.assertEqual(json.loads(paths.creature.read_text(encoding="utf-8")), creature, damaged)
            self.assertEqual(load_creature(paths, choose=last_option), creature, "the fresh pick is kept for life")

    def test_a_missing_file_is_a_first_pick_and_logs_no_error(self) -> None:
        paths = Paths(temp_dir(self))
        with self.assertNoLogs(LOG, level="ERROR"):
            load_creature(paths)

    def test_a_valid_file_is_never_rewritten(self) -> None:
        paths = Paths(temp_dir(self))
        load_creature(paths)
        before = (paths.creature.read_bytes(), paths.creature.stat().st_mtime_ns)
        for choose in (first_option, last_option):
            load_creature(paths, choose=choose)
        self.assertEqual((paths.creature.read_bytes(), paths.creature.stat().st_mtime_ns), before)
        self.assertEqual([path.name for path in paths.state.iterdir()], ["creature.json"], "no temporary file is left")

    def test_a_folder_that_cannot_be_written_says_what_happened_and_what_to_do(self) -> None:
        paths = Paths(temp_dir(self))
        with mock.patch("core.creature.os.replace", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(OSError) as raised:
                load_creature(paths)
        self.assertIn(str(paths.creature), str(raised.exception))
        self.assertIn("reload the page", str(raised.exception))
        self.assertFalse(paths.creature.exists(), "nothing half written is taken for the creature")
        self.assertEqual(load_creature(paths)["species"] in SPECIES, True, "the next read picks once the folder works")

    def test_the_creature_is_outside_the_body_and_no_option_changes_it(self) -> None:
        paths = Paths(temp_dir(self))
        self.assertTrue(paths.creature.is_relative_to(paths.state))
        self.assertFalse(paths.creature.is_relative_to(paths.body))
        self.assertEqual([name for name in OPTION_SPECS if "creature" in name], [])

    def test_setup_picks_the_creature_and_a_second_setup_keeps_it(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        sandbox = FakeSandbox(paths.root, paths.body)
        setup(paths, fast_settings(paths), sandbox, shortcut=lambda path: "fake.lnk")
        first = json.loads(paths.creature.read_text(encoding="utf-8"))
        self.assertIn(first["species"], SPECIES)
        setup(paths, fast_settings(paths), sandbox, shortcut=lambda path: "fake.lnk")
        self.assertEqual(json.loads(paths.creature.read_text(encoding="utf-8")), first)


class LineageRuleTests(unittest.TestCase):
    """decide_lineage: the urge mix of every wake so far names the lineage (the rule is in core.creature)."""

    def test_each_mix_names_its_lineage(self) -> None:
        cases = {
            "scholar": wakes({"EXAM": 30, "STUDY": 25, "IMPROVE": 30}),
            "wanderer": wakes({"EXPLORE": 50, "IMPROVE": 30}),
            "guardian": wakes({"PRUNE": 25, "HEAL-REPAIR": 25, "IMPROVE": 30}),
            "trickster": wakes({"PLAY": 50, "IMPROVE": 30}),
            "weaver": wakes({"IMPROVE": 80}, lanes=3),
            "alchemist": wakes({"IMPROVE": 80}, kinds=["self/loops", "memory/lessons.md"]),
            "sentinel": wakes({"IMPROVE": 30, "EXPLORE": 30, "PLAY": 30}, revert_every=0),
        }
        for lineage, rows in cases.items():
            self.assertEqual(decide_lineage(rows), lineage, lineage)

    def test_a_tidy_wake_counts_as_guardian(self) -> None:
        """P-58 B4: sorting its own clutter is a Guardian's work, like PRUNE."""
        self.assertEqual(decide_lineage(wakes({"TIDY": 50, "IMPROVE": 30})), "guardian")
        self.assertEqual(DOING["TIDY"], DOING["PRUNE"])

    def test_a_balanced_mix_is_a_weaver_and_the_names_are_seven(self) -> None:
        self.assertEqual(decide_lineage(wakes({"EXAM": 20, "EXPLORE": 20, "PLAY": 20, "PRUNE": 20, "IMPROVE": 20})), "weaver")
        self.assertEqual(decide_lineage([]), "weaver")
        self.assertEqual(len(LINEAGES), 7)
        self.assertTrue(all(spec["label"] and re.fullmatch(r"#[0-9a-f]{6}", spec["accent"]) for spec in LINEAGES.values()))

    def test_a_sentinel_needs_its_whole_run_and_rows_without_a_wake_count_for_nothing(self) -> None:
        run = [{"wake": number, "urge": "PLAY", "verdict": "KEPT"} for number in range(1, SENTINEL_RUN + 1)]
        self.assertEqual(decide_lineage(run), "sentinel")
        broken = run[:SENTINEL_RUN // 2] + [{"wake": 999, "urge": "PLAY", "verdict": "REVERTED"}] + run[SENTINEL_RUN // 2 + 1:]
        self.assertEqual(decide_lineage(broken), "trickster")
        junk = [{"wake": "seven", "urge": "EXAM"}, {"urge": "EXAM"}, {"wake": True, "urge": "EXAM"}] * 30
        self.assertEqual(decide_lineage(junk + wakes({"EXPLORE": 10})), "wanderer")


class LineageStorageTests(unittest.TestCase):
    def history_reader(self, rows: list[dict[str, object]]) -> tuple[list[int], object]:
        calls: list[int] = []

        def every_row() -> list[dict[str, object]]:
            calls.append(1)
            return rows
        return calls, every_row

    def test_before_adult_the_lineage_is_not_decided_and_no_history_is_read(self) -> None:
        paths = Paths(temp_dir(self))
        calls, every_row = self.history_reader(wakes({"EXAM": 50}))
        status = creature_status(paths, [{"wake": int(ADULT_NEED) - 1}], every_row)
        self.assertIsNone(status["lineage"])
        self.assertEqual(calls, [])
        self.assertNotIn("lineage", json.loads(paths.creature.read_text(encoding="utf-8")))

    def test_the_lineage_is_decided_once_at_adult_and_never_changes(self) -> None:
        paths = Paths(temp_dir(self))
        calls, every_row = self.history_reader(wakes({"EXAM": 60, "IMPROVE": 30}))
        self.assertEqual(creature_status(paths, adult_progress(), every_row)["lineage"], "scholar")
        stored = json.loads(paths.creature.read_text(encoding="utf-8"))
        self.assertEqual(stored["lineage"], "scholar")
        before = (paths.creature.read_bytes(), paths.creature.stat().st_mtime_ns)
        later_calls, later = self.history_reader(wakes({"PLAY": 90}))
        for _ in range(3):
            self.assertEqual(creature_status(paths, [{"wake": 40000}], later)["lineage"], "scholar")
        self.assertEqual((calls, later_calls), ([1], []), "the whole history is read once, at the decision")
        self.assertEqual((paths.creature.read_bytes(), paths.creature.stat().st_mtime_ns), before)
        self.assertEqual(load_creature(paths)["lineage"], "scholar")

    def test_an_older_file_without_a_lineage_is_upgraded_in_place(self) -> None:
        paths = Paths(temp_dir(self))
        paths.state.mkdir(parents=True)
        paths.creature.write_text(json.dumps(OLD_CREATURE), encoding="utf-8")
        _, every_row = self.history_reader(wakes({"EXPLORE": 70, "IMPROVE": 10}))
        with self.assertNoLogs(LOG, level="ERROR"):
            status = creature_status(paths, adult_progress(), every_row)
        self.assertEqual(json.loads(paths.creature.read_text(encoding="utf-8")), OLD_CREATURE | {"lineage": "wanderer"})
        self.assertEqual({key: status[key] for key in OLD_CREATURE}, OLD_CREATURE, "the same creature, only upgraded")
        self.assertEqual([path.name for path in paths.state.iterdir()], ["creature.json"], "written whole, no temporary file left")

    def test_a_lineage_this_version_does_not_know_is_decided_again_and_the_creature_kept(self) -> None:
        paths = Paths(temp_dir(self))
        paths.state.mkdir(parents=True)
        paths.creature.write_text(json.dumps(OLD_CREATURE | {"lineage": "dragon"}), encoding="utf-8")
        with self.assertLogs(LOG, level="ERROR") as logged:
            status = creature_status(paths, adult_progress(), lambda: wakes({"PLAY": 70, "IMPROVE": 10}))
        self.assertIn("creature.json", "\n".join(logged.output))
        self.assertEqual(status["name"], OLD_CREATURE["name"])
        self.assertEqual(status["lineage"], "trickster")

    def test_a_lineage_that_cannot_be_written_says_what_to_do(self) -> None:
        paths = Paths(temp_dir(self))
        load_creature(paths)
        with mock.patch("core.creature.os.replace", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(OSError) as raised:
                creature_status(paths, adult_progress(), lambda: [])
        self.assertIn("reload the page", str(raised.exception))
        self.assertNotIn("lineage", json.loads(paths.creature.read_text(encoding="utf-8")))


class CreatureStatusTests(DashboardCase):
    def status(self) -> dict[str, object]:
        return json.loads(self.request("GET", "/api/status")[1])

    def test_the_first_status_read_picks_the_creature_and_carries_it(self) -> None:
        self.assertFalse(self.org.paths.creature.exists())
        creature = self.status()["creature"]
        self.assertEqual(set(creature), {"species", "name", "born", "progress", "lineage"})
        self.assertIsNone(creature["lineage"], "an egg has no lineage yet")
        self.assertIn(creature["species"], SPECIES)
        self.assertTrue(self.org.paths.creature.is_file())
        self.assertEqual(self.status()["creature"], creature, "every poll shows the same creature")

    def test_progress_is_the_newest_wake_the_history_holds_and_only_goes_up(self) -> None:
        self.assertEqual(self.status()["creature"]["progress"], 0)
        write_history(self.org, range(1, 21))
        self.assertEqual(self.status()["creature"]["progress"], 20)
        write_history(self.org, range(1, 31), bad_after=4)
        self.assertEqual(self.status()["creature"]["progress"], 30, "a row without a wake number is no progress")

    def test_the_status_carries_the_lineage_from_the_whole_history_at_adult(self) -> None:
        write_history(self.org, range(1, int(ADULT_NEED) + 2))  # every row KEPT: one long run
        creature = self.status()["creature"]
        self.assertEqual(creature["lineage"], "sentinel")
        self.assertEqual(json.loads(self.org.paths.creature.read_text(encoding="utf-8"))["lineage"], "sentinel")

    def test_a_creature_that_cannot_be_kept_is_said_in_the_status_and_the_rest_still_answers(self) -> None:
        with mock.patch("core.creature.os.replace", side_effect=PermissionError(13, "denied")):
            status = self.status()
        self.assertIn("creature.json", status["creature"]["error"])
        self.assertIn("live", status, "one panel that fails never breaks the others")

    def test_a_creature_file_that_cannot_be_read_is_replaced_in_the_status(self) -> None:
        self.org.paths.state.mkdir(parents=True, exist_ok=True)
        self.org.paths.creature.write_text("{broken", encoding="utf-8")
        with self.assertLogs(LOG, level="ERROR"):
            creature = self.status()["creature"]
        self.assertIn(creature["species"], SPECIES)


class CreatureOwnerTests(OwnerCase):
    def test_the_creature_is_for_the_owner_only(self) -> None:
        self.assert_refused(self.send("GET", "/api/status"))
        self.assertFalse(self.paths.creature.exists(), "a visitor without the key picks nothing")
        status, _, text = self.send("GET", "/api/status", cookie=self.board.owner_key)
        self.assertEqual(status, 200)
        creature = json.loads(text)["creature"]
        self.assertIn("lineage", creature)
        self.assertIn(creature["name"], self.paths.creature.read_text(encoding="utf-8"))
        refused = self.send("GET", "/api/status")[2]
        self.assertNotIn(creature["name"], refused)
        self.assertNotIn("creature", refused)
        self.assertNotIn("lineage", refused)


class CreatureDataTests(unittest.TestCase):
    def test_every_tool_and_urge_maps_to_a_known_activity(self) -> None:
        loop_urges = tuple(loop.name.upper() for loop in BUILTIN_LOOPS)
        names = {*MAIN_TOOLS, *CHAT_TOOLS, *LENT_SCHEMAS, *LENT_BY_PERMISSION, *REFLEX_URGES, *loop_urges}
        self.assertEqual(names - set(DOING), set(), "every tool a wake can call and every urge it can have")
        self.assertEqual(set(DOING.values()) - set(ACTIVITIES), set())
        self.assertTrue(set(URGE_FIRST) <= set(DOING))
        self.assertIn("thinking", ACTIVITIES, "the fallback")

    def test_the_activities_cover_what_the_owner_asked_for(self) -> None:
        wanted = {"writing", "reading", "running", "searching", "exam", "lanes", "blueprint", "talking", "pruning", "repair",
                  "exploring", "play", "idle", "asleep", "sick", "happy", "sad", "compacting", "downloading", "waiting",
                  "committing", "startled", "timeout"}
        self.assertEqual(wanted - set(ACTIVITIES), set())
        self.assertGreaterEqual(len(IDLE_LOOPS) - 1, 4, "four idle loops beside idle")
        self.assertGreaterEqual(len(DREAM_LOOPS) - 1, 2, "two dream bubbles")
        self.assertTrue(set(IDLE_LOOPS) | set(DREAM_LOOPS) <= set(ACTIVITIES))

    def test_seven_forms_begin_with_the_hatchling_and_the_adult_form_with_the_adult_phase(self) -> None:
        phases = dict(PHASES)
        self.assertEqual([name for name, _ in FORMS], ["baby", "toddler", "child", "teen", "adult", "prime", "final"])
        starts = [start for _, start in FORMS]
        self.assertEqual(starts, sorted(set(starts)))
        self.assertEqual((starts[0], dict(FORMS)["adult"]), (phases["hatchling"], phases["adult"]))
        self.assertLessEqual(starts[-1], 80)


class CreatureCardMarkupTests(unittest.TestCase):
    def test_the_card_is_first_in_the_grid_above_the_chat_card(self) -> None:
        self.assertRegex(PAGE, r'<main class="grid">\s*<div class="card creature span-all" id="creature-card"')
        self.assertLess(PAGE.index('id="creature-card"'), PAGE.index('id="chat-card"'))
        self.assertLess(PAGE.index('id="creature-card"'), PAGE.index("<h2>Chat</h2>"))
        for other in (JOURNAL_PAGE, SETTINGS_PAGE):
            self.assertNotIn("creature", other)

    def test_the_card_is_an_image_with_a_label_the_script_keeps_current(self) -> None:
        card = re.search(r'<div class="card creature[^>]*id="creature-card"[^>]*>', PAGE).group(0)  # type: ignore[union-attr]
        self.assertIn('role="img"', card)
        self.assertIn('aria-label="', card)
        self.assertIn("setAttribute('aria-label'", self.creature_script())
        self.assertRegex(PAGE, r'<canvas id="creature-sprite"[^>]*aria-hidden="true"')

    def test_the_card_grows_taller_on_a_desktop_and_stays_compact_on_a_phone(self) -> None:
        height = int(re.search(r"\.creature-stage\{[^}]*?height:(\d+)px", PAGE).group(1))  # type: ignore[union-attr]
        self.assertTrue(180 <= height <= 220, height)
        blocks = re.findall(r"@media \(max-width:\d+px\)\{(.*?)\n\}", PAGE, re.DOTALL)
        phone = next(block for block in blocks if ".creature{" in block)
        self.assertRegex(phone, r"\.creature\{[^}]*flex-direction:column")
        self.assertTrue(int(re.search(r"\.creature-stage\{[^}]*?height:(\d+)px", phone).group(1)) <= 160)  # type: ignore[union-attr]
        self.assertRegex(PAGE, r"\.creature-sprite\{[^}]*image-rendering:pixelated")

    def test_the_creature_script_builds_no_markup_and_writes_the_name_as_text(self) -> None:
        script = self.creature_script()
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("insertAdjacentHTML", script)
        self.assertIn("textContent", script)
        self.assertIn("visibilitychange", script)
        self.assertIn("prefers-reduced-motion", script)
        self.assertIn("devicePixelRatio", script)
        self.assertEqual(script.count("setInterval("), 1, "one timer")
        self.assertNotRegex(script, r"https?://", "no outside assets")

    def creature_script(self) -> str:
        return next(script for script in page_scripts(PAGE) if "CREATURE_DATA" in script)


CANVAS_STUB = r"""
FakeNode.prototype.getContext = function () {
  if (!this.context2d) {
    const canvas = this;
    this.context2d = {canvas, imageSmoothingEnabled: true, drawn: null, puts: 0,
      createImageData: (width, height) => ({width, height, data: new Uint8ClampedArray(width * height * 4)}),
      putImageData(image) { canvas.image = image; this.puts++; },
      clearRect() {}, drawImage(source, ...box) { this.drawn = source; this.box = box; }};
  }
  return this.context2d;
};
"""

CREATURE_CASES = r"""
const PHASES = ['egg', 'hatchling', 'youngling', 'juvenile', 'adult', 'elder', 'sage', 'ancient', 'titan', 'mythic', 'celestial', 'astral', 'cosmic', 'radiant', 'eternal'];
const PHASE_WAKES = [1, 2, 8, 25, 80, 150, 300, 600, 1200, 2500, 5000, 10000, 20000, 35000, 50000];
const FORMS = ['baby', 'toddler', 'child', 'teen', 'adult', 'prime', 'final'];
const LAST_NEED = 50000;
const plain = value => JSON.parse(JSON.stringify(value));
const quote = value => JSON.stringify(value);
const pixels = image => Array.prototype.join.call(image.data);
const status = (over = {}) => ({live: {state: 'sleeping', wake: 107, urge: 'IMPROVE', tool: ''}, paused: false, journal: [], lanes: [],
  mind: {base_url: 'http://127.0.0.1:1/v1', failing_since: null}, creature: {species: 'blob', name: 'Tensorpuff', born: 1700000000, progress: 60, lineage: null}, ...over});
const creatureAt = (progress, lineage = null) => ({species: 'blob', name: 'Tensorpuff', born: 1700000000, progress, lineage});
async function openHome(current, options) {
  const page = openPage(payload.home, () => [200, current.status], options);
  page.run('Math.random = () => 0.5');  // no rare variant unless a case asks for one
  await settle();
  return page;
}
async function poll(page) { page.run('refresh()'); await settle(); }
const running = page => page.timers.filter(timer => !timer.cleared && timer.ms < 1000);
const line = page => page.byId('creature-line').textContent;
const render = (page, spec) => page.run('creatureRender(' + quote(spec) + ')');
const loopOf = (page, spec) => page.run('creatureLoop(' + quote(spec) + ')');
const formStep = (page, name) => page.run('CREATURE_FORMS').find(form => form.name === name).from;

async function growthCase() {
  const page = await openHome({status: status()});
  const need = step => page.run('growthThreshold(' + step + ')');
  const steps = page.run('CREATURE_STEPS');
  const ratio = page.run('GROWTH_RATIO');
  assert.strictEqual(page.run('GROWTH_LAST_NEED'), LAST_NEED);
  assert.ok(steps >= 75 && steps <= 85, 'about 80 steps, not ' + steps);
  assert.ok(ratio > 1.05 && ratio < 1.2, 'a steady ratio, not ' + ratio);
  const gaps = [];
  for (let step = 2; step <= steps; step++) gaps.push(need(step) - need(step - 1));
  assert.strictEqual(need(1), 0, 'step 1 needs no progress');
  assert.ok(Math.abs(need(steps) / LAST_NEED - 1) < 0.01, 'the last step comes at wake ' + LAST_NEED + ', not ' + need(steps));
  assert.strictEqual(page.run('growthStep(' + LAST_NEED + ')'), steps, 'wake 50,000 is the last step');
  assert.ok(page.run('growthStep(' + LAST_NEED * 0.9 + ')') < steps, 'wake 45,000 is not yet');
  assert.ok(page.run('growthStep(3)') >= 2, 'step 2 or 3 is reached by wake 3');
  gaps.forEach((gap, index) => { if (index) assert.ok(Math.abs(gap / gaps[index - 1] - ratio) < 1e-9, 'each step needs the same ratio more, step ' + (index + 2)); });
  assert.ok(gaps[0] > 0 && gaps.every((gap, index) => !index || gap > gaps[index - 1]), 'the gaps widen');
  const walked = plain(page.run('Array.from({length: ' + (Math.ceil(need(steps)) + 60) + '}, (_, progress) => growthStep(progress))'));
  walked.forEach((step, index) => { if (index) assert.ok(step === walked[index - 1] || step === walked[index - 1] + 1, 'one step at a time at ' + index); });
  assert.deepStrictEqual([walked[0], walked[walked.length - 1]], [1, steps]);
  for (let step = 1; step <= steps; step++) assert.strictEqual(page.run('growthStep(' + Math.ceil(need(step)) + ')'), step, 'each step is reached');
  for (const bad of ['undefined', 'null', 'NaN', '-3', "'x'", '({})']) assert.strictEqual(page.run('growthStep(' + bad + ')'), 1, bad);
  assert.ok(need(steps) - need(steps - 1) >= 4000, 'the last step alone takes thousands: ' + (need(steps) - need(steps - 1)));
  assert.ok(page.run('growthSize(' + steps + ')') <= 200 && page.run('growthSize(1)') >= 96, 'the sprite fits the card');
  for (let step = 2; step <= steps; step++) assert.ok(page.run('growthSize(' + step + ')') >= page.run('growthSize(' + (step - 1) + ')'), 'never shrinks at step ' + step);
  assert.ok(Math.abs(need(page.run('CREATURE_PHASES')[4].from) - payload.adultNeed) < 1e-6, 'the core decides the lineage at the wake the page shows the adult');
}

async function phaseCase() {
  const page = await openHome({status: status()});
  const phases = plain(page.run('CREATURE_PHASES'));
  const steps = page.run('CREATURE_STEPS');
  const need = step => page.run('growthThreshold(' + step + ')');
  const adult = PHASES.indexOf('adult');
  assert.deepStrictEqual(phases.map(phase => phase.name), PHASES);
  assert.strictEqual(phases[0].from, 1);
  const name = step => page.run('growthPhase(' + step + ').name');
  phases.forEach((phase, index) => {
    assert.strictEqual(name(phase.from), phase.name, 'the first step of ' + phase.name);
    if (!index) return;
    assert.ok(phase.from > phases[index - 1].from + 1, phases[index - 1].name + ' lasts more than one step');
    assert.strictEqual(name(phase.from - 1), phases[index - 1].name, 'the step before ' + phase.name);
    assert.ok(Math.abs(need(phase.from) / PHASE_WAKES[index] - 1) < 0.1, phase.name + ' begins near wake ' + PHASE_WAKES[index] + ', not ' + need(phase.from));
    if (index > adult) assert.ok(need(phase.from) / need(phases[index - 1].from) < 2.4, phase.name + ' comes about every doubling of wakes');
  });
  assert.strictEqual(name(steps), phases[phases.length - 1].name);
  assert.strictEqual(name(0), 'egg');
  assert.ok(Math.ceil(need(phases[1].from)) <= 3, 'the egg hatches within the first 3 wakes');
  assert.deepStrictEqual(plain(page.run('CREATURE_FORMS')).map(form => form.name), FORMS);
  assert.strictEqual(page.run('creatureForm(1).index'), -1, 'the egg is no form yet');
  FORMS.forEach((form, index) => assert.strictEqual(page.run('creatureForm(' + formStep(page, form) + ').name'), form));
}

async function activityLoopsCase() {
  const page = await openHome({status: status()});
  const fps = page.run('CREATURE_FPS');
  assert.ok(fps >= 8 && fps <= 10, 'frames a second: ' + fps);
  assert.ok(page.run('CREATURE_PIXELS') >= 48, 'at least 48 by 48');
  const activities = Object.keys(page.run('CREATURE_ACTIVITIES'));
  assert.deepStrictEqual(activities.sort(), [...payload.activities].sort());
  const step = formStep(page, 'adult');
  for (const species of payload.species) {
    const idle = pixels(loopOf(page, {species, step, lineage: 'scholar', activity: 'idle'})[0]);
    for (const activity of activities) {
      const where = species + ' ' + activity;
      const loop = loopOf(page, {species, step, lineage: 'scholar', activity, dreams: ['writing', 'exam']});
      assert.ok(loop.length >= 6, where + ' has at least 6 frames, not ' + loop.length);
      const size = page.run('CREATURE_PIXELS');
      for (const frame of loop) {
        assert.deepStrictEqual([frame.width, frame.height, frame.data.length], [size, size, size * size * 4], where + ' is one frame size');
      }
      assert.ok(new Set(loop.map(pixels)).size >= 3, where + ' moves');
      if (activity !== 'idle') assert.notStrictEqual(pixels(loop[0]), idle, where + ' looks unlike idle');
    }
  }
}

async function formsCase() {
  const page = await openHome({status: status()});
  const opaque = image => { const set = new Set(); for (let at = 3; at < image.data.length; at += 4) if (image.data[at]) set.add(at); return set; };
  const adultStep = formStep(page, 'adult');
  for (const species of payload.species) {
    const steps = [1, ...FORMS.map(form => formStep(page, form))];
    const bodies = steps.map((step, index) => render(page, {species, step, lineage: index > 4 ? 'weaver' : null, activity: 'idle', frame: 0, bare: true}));
    bodies.forEach((body, index) => {
      assert.ok(opaque(body).size > 150, species + ' form ' + index + ' is drawn');
      if (index) assert.notStrictEqual(pixels(body), pixels(bodies[index - 1]), species + ' ' + (FORMS[index - 1]) + ' has a body of its own');
    });
    const sizes = bodies.slice(1).map(body => opaque(body).size);
    assert.ok(sizes[sizes.length - 1] > sizes[0] * 2, species + ' the final form is far bigger than the baby: ' + sizes);
    const looks = [null, ...Object.keys(page.run('CREATURE_LINEAGES'))].map(lineage => pixels(render(page, {species, step: adultStep, lineage, activity: 'idle', frame: 0, bare: true})));
    assert.strictEqual(new Set(looks).size, looks.length, species + ' every lineage changes the adult');
    const finals = Object.keys(page.run('CREATURE_LINEAGES')).map(lineage => pixels(render(page, {species, step: formStep(page, 'final'), lineage, activity: 'idle', frame: 0, bare: true})));
    assert.strictEqual(new Set(finals).size, finals.length, species + ' every lineage has its own final form');
  }
  const silhouettes = payload.species.map(species => opaque(render(page, {species, step: adultStep, lineage: null, activity: 'idle', frame: 0, bare: true})));
  silhouettes.forEach((one, index) => silhouettes.slice(index + 1).forEach(other => {
    assert.ok([...one].filter(at => !other.has(at)).length >= 60, 'the species read as themselves');
  }));
}

async function phaseLayersCase() {
  const page = await openHome({status: status()});
  const phases = plain(page.run('CREATURE_PHASES'));
  for (const species of payload.species) {
    phases.slice(1).forEach(phase => {
      const now = pixels(render(page, {species, step: phase.from, lineage: 'guardian', activity: 'idle', frame: 0}));
      const before = pixels(render(page, {species, step: phase.from - 1, lineage: 'guardian', activity: 'idle', frame: 0}));
      assert.notStrictEqual(now, before, species + ' gains something at ' + phase.name);
    });
    const eternal = loopOf(page, {species, step: 80, lineage: 'guardian', activity: 'idle'});
    assert.ok(new Set(eternal.map(pixels)).size >= 4, species + ' the eternal shimmers');
  }
}

async function performanceCase() {
  const page = await openHome({status: status()});
  const steps = [1, ...FORMS.map(form => formStep(page, form)), 80];
  for (const species of payload.species) for (const step of steps) {
    const started = performance.now();
    page.run('creatureLoop(' + quote({species, step, lineage: 'alchemist', activity: 'writing'}) + ')');
    const took = performance.now() - started;
    assert.ok(took < 200, species + ' step ' + step + ' took ' + took.toFixed(1) + ' ms to pre-render');
  }
}

async function doingCase() {
  const page = await openHome({status: status()});
  const known = page.run('CREATURE_ACTIVITIES');
  for (const [name, activity] of Object.entries(page.run('CREATURE_DOING'))) {
    assert.ok(activity in known, name + ' maps to ' + activity);
    assert.strictEqual(page.run('creatureDoing(' + quote(name) + ')'), activity);
  }
  for (const unknown of ['no_such_tool', '', 'NEW-LOOP', undefined, null, 7]) assert.strictEqual(page.run('creatureDoing(' + quote(unknown) + ')'), 'thinking', String(unknown));
  const memory = {seenWake: 107, lastTool: '', lastWake: 0};
  const doing = (over, seen = memory) => page.run('creatureActivity(' + quote(status(over)) + ',' + quote(seen) + ')');
  const waking = (tool, urge = 'IMPROVE', extra = {}) => ({live: {state: 'waking', wake: 108, urge, tool}, ...extra});
  assert.strictEqual(doing(waking('write_file')), 'writing');
  assert.strictEqual(doing(waking('read_file')), 'reading');
  assert.strictEqual(doing(waking('web_search')), 'searching');
  assert.strictEqual(doing(waking('write_file', 'EXAM')), 'exam', 'an exam shows whatever tool it uses');
  assert.strictEqual(doing(waking('', 'STUDY')), 'compacting');
  assert.strictEqual(doing(waking('', 'SOMETHING_NEW')), 'thinking');
  assert.strictEqual(doing(waking('mystery_tool', 'SOMETHING_NEW', {lanes: [{}, {}, {}]})), 'lanes', 'lanes running beside it');
  assert.strictEqual(doing(waking('mystery_tool', 'SOMETHING_NEW')), 'thinking');
  assert.strictEqual(doing({live: {state: 'waiting for the model node', wake: 108}}), 'waiting');
  assert.strictEqual(doing(waking('run_python'), {seenWake: 107, lastTool: 'finish', lastWake: 108}), 'startled', 'finish refused: a check failed');
  assert.strictEqual(doing(waking('finish'), {seenWake: 107, lastTool: 'finish', lastWake: 108}), 'committing');
  assert.strictEqual(doing({live: {state: 'sleeping', wake: 107}}), 'asleep');
  assert.strictEqual(doing({live: {state: 'stopped'}}), 'idle');
  assert.strictEqual(doing({paused: true, live: {state: 'waking', wake: 108, tool: 'write_file'}}), 'idle', 'paused is idle');
  assert.strictEqual(doing({mind: {failing_since: 1700000000}, paused: true}), 'sick');
  const news = (verdict, ended = '') => ({journal: [{wake: 108, verdict, ended}], live: {state: 'sleeping', wake: 108}});
  assert.strictEqual(doing(news('KEPT')), 'happy');
  assert.strictEqual(doing(news('REVERTED')), 'sad');
  assert.strictEqual(doing(news('KEPT', 'its time ran out after 40 steps, before it called finish')), 'timeout');
  assert.strictEqual(doing(news('KEPT'), {seenWake: 108}), 'asleep', 'news for one poll only');
  assert.strictEqual(doing(news('KEPT'), {}), 'asleep', 'the first poll of a page is no news');
}

async function renderCase() {
  const current = {status: status({live: {state: 'waking', wake: 114, urge: 'IMPROVE', tool: 'write_file'}})};
  const page = await openHome(current);
  const text = id => page.byId(id).textContent;
  const step = page.run('growthStep(60)');
  const phase = page.run('growthPhase(' + step + ').name');
  assert.strictEqual(text('creature-name'), 'Tensorpuff');
  assert.strictEqual(line(page), 'Tensorpuff is writing code (wake 114)');
  assert.strictEqual(text('creature-species'), page.run('CREATURE_DATA.species.blob.label'));
  assert.strictEqual(text('creature-step'), 'Step ' + step + ' of ' + page.run('CREATURE_STEPS'));
  assert.strictEqual(text('creature-phase').toLowerCase(), phase);
  assert.strictEqual(text('creature-lineage'), 'lineage: not decided yet');
  const label = page.byId('creature-card').attrs['aria-label'];
  assert.ok(['Tensorpuff', phase, page.run('creatureForm(' + step + ').name'), 'writing code', 'not decided'].every(word => label.includes(word)), label);
  const sprite = page.byId('creature-sprite');
  const context = sprite.getContext('2d');
  const frames = page.run('creature.frames');
  assert.ok(frames.length >= 6, 'pre-rendered frames');
  assert.strictEqual(context.drawn, frames[0], 'frame 0 is shown');
  assert.strictEqual(context.imageSmoothingEnabled, false, 'crisp pixels');
  assert.strictEqual(sprite.style.width, page.run('growthSize(' + step + ')') + 'px');
  assert.strictEqual(sprite.width % page.run('CREATURE_PIXELS'), 0, 'a whole number of device pixels a pixel');
  const [timer, ...rest] = running(page);
  assert.strictEqual(rest.length, 0, 'one frame timer');
  assert.ok(timer.ms >= 100 && timer.ms <= 125, 'eight to ten frames a second: ' + timer.ms);
  const puts = frames.map(frame => frame.getContext('2d').puts);
  timer.handler();
  assert.strictEqual(context.drawn, frames[1], 'the timer swaps the frame');
  for (let tick = 0; tick < frames.length - 1; tick++) timer.handler();
  assert.strictEqual(context.drawn, frames[0], 'the loop comes round');
  assert.deepStrictEqual(frames.map(frame => frame.getContext('2d').puts), puts, 'the timer only blits: nothing is drawn again');
  for (let at = 0; at < 4; at++) await poll(page);
  assert.strictEqual(running(page).length, 1, 'polling never starts a second timer');
  assert.strictEqual(page.run('creature.frames'), frames, 'an unchanged poll renders nothing again');
  page.context.devicePixelRatio = 2;
  current.status = status({live: {state: 'waking', wake: 114, urge: 'IMPROVE', tool: 'read_file'}, creature: creatureAt(60, 'scholar')});
  await poll(page);
  assert.strictEqual(line(page), 'Tensorpuff is reading files (wake 114)');
  const wanted = Math.round(page.run('growthSize(' + step + ')') * 2 / page.run('CREATURE_PIXELS')) * page.run('CREATURE_PIXELS');
  assert.strictEqual(sprite.width, wanted, 'sharp on a dense screen');
}

async function lineageCase() {
  const adultWake = Math.ceil(payload.adultNeed);
  const current = {status: status({creature: creatureAt(adultWake + 5, 'scholar')})};
  const page = await openHome(current);
  assert.strictEqual(page.byId('creature-lineage').textContent, 'lineage: Scholar');
  assert.ok(page.byId('creature-card').attrs['aria-label'].includes('Scholar'));
  current.status = status({creature: creatureAt(adultWake + 5, 'not-a-lineage')});
  await poll(page);
  assert.strictEqual(page.byId('creature-lineage').textContent, 'lineage: not decided yet', 'one this page does not know');
}

async function evolveMomentCase() {
  const adultWake = Math.ceil(payload.adultNeed);
  const current = {status: status({creature: creatureAt(adultWake - 1)})};
  const page = await openHome(current);
  assert.ok(line(page).startsWith('Tensorpuff is asleep'), line(page));
  current.status = status({creature: creatureAt(adultWake, 'scholar')});
  await poll(page);
  assert.strictEqual(line(page), 'Tensorpuff evolved into a Scholar adult!');
  const intro = page.run('creature.intro');
  assert.ok(intro.length >= 6, 'a transformation plays');
  const context = page.byId('creature-sprite').getContext('2d');
  assert.strictEqual(context.drawn, intro[0]);
  const [timer] = running(page);
  for (let tick = 0; tick < intro.length; tick++) timer.handler();
  assert.strictEqual(context.drawn, page.run('creature.frames')[0], 'it settles into the new form');
  assert.strictEqual(page.run('creature.intro').length, 0, 'once');
  await poll(page);
  assert.ok(line(page).startsWith('Tensorpuff is asleep'), 'the moment is for one poll: ' + line(page));
  current.status = status({creature: creatureAt(adultWake + 3, 'scholar')});
  await poll(page);
  assert.ok(line(page).startsWith('Tensorpuff is asleep') && page.run('creature.intro').length === 0, 'no moment without a new phase');
  const calmCurrent = {status: status({creature: creatureAt(adultWake - 1)})};
  const calm = await openHome(calmCurrent, {reducedMotion: true});
  calmCurrent.status = status({creature: creatureAt(adultWake, 'scholar')});
  await poll(calm);
  assert.strictEqual(line(calm), 'Tensorpuff evolved into a Scholar adult!');
  assert.strictEqual(calm.run('creature.intro').length, 0, 'reduced motion: just the new form');
  assert.strictEqual(calm.byId('creature-sprite').getContext('2d').drawn, calm.run('creature.frames')[0]);
}

async function anniversaryCase() {
  const current = {status: status({creature: creatureAt(1999, 'wanderer')})};
  const page = await openHome(current);
  current.status = status({creature: creatureAt(2000, 'wanderer')});
  await poll(page);
  assert.strictEqual(line(page), 'Tensorpuff celebrates 2,000 wakes!');
  assert.ok(page.run('creature.intro').length >= 6, 'a flourish plays');
  await poll(page);
  assert.ok(line(page).startsWith('Tensorpuff is asleep'), line(page));
}

async function rotationCase() {
  const current = {status: status({live: {state: 'stopped', wake: 107}})};
  const page = await openHome(current);
  const fps = page.run('CREATURE_FPS');
  assert.strictEqual(page.run('creature.variant'), 'idle');
  const [timer] = running(page);
  for (let tick = 0; tick < 29 * fps; tick++) timer.handler();
  assert.strictEqual(page.run('creature.variant'), 'idle', 'not before 30 s');
  const seen = new Set(['idle']);
  for (let tick = 0; tick < 5 * 61 * fps; tick++) { timer.handler(); seen.add(page.run('creature.variant')); }
  assert.ok(seen.size >= 5, 'idle rotates through its loops: ' + [...seen]);
  assert.strictEqual(running(page).length, 1, 'still one timer');
  current.status = status({live: {state: 'sleeping', wake: 109}, journal: [{wake: 109, verdict: 'KEPT', urge: 'EXAM'}, {wake: 108, verdict: 'KEPT', urge: 'PLAY'}]});
  await poll(page);
  await poll(page);
  const dreams = new Set();
  const [sleeper] = running(page);
  for (let tick = 0; tick < 4 * 61 * fps; tick++) { sleeper.handler(); dreams.add(page.run('creature.variant')); }
  assert.ok(dreams.has('dream') && dreams.has('dream2'), 'two dream bubbles: ' + [...dreams]);
  assert.deepStrictEqual(plain(page.run('creature.dreams')), ['exam', 'play'], 'it dreams of what it did lately');
}

async function rareCase() {
  const current = {status: status()};
  const page = await openHome(current);
  page.run('Math.random = () => 0.001');
  await poll(page);
  assert.ok(page.run('creature.rare'), 'one poll in 200 is rare');
  assert.ok(line(page).includes('shimmers'), line(page));
  page.run('Math.random = () => 0.5');
  await poll(page);
  assert.ok(!page.run('creature.rare') && !line(page).includes('shimmers'));
  const plainLoop = loopOf(page, {species: 'owl', step: 30, lineage: 'sentinel', activity: 'idle'});
  const rareLoop = loopOf(page, {species: 'owl', step: 30, lineage: 'sentinel', activity: 'idle', rare: true});
  assert.notStrictEqual(pixels(rareLoop[0]), pixels(plainLoop[0]), 'the rare variant looks different');
}

async function textCase() {
  const current = {status: status({creature: {species: 'owl', name: '<img src=x onerror=alert(1)>', born: 1, progress: 0, lineage: null}, paused: true})};
  const page = await openHome(current);
  assert.strictEqual(page.byId('creature-name').textContent, '<img src=x onerror=alert(1)>');
  assert.strictEqual(page.byId('creature-name').children.length, 0);
  assert.ok(line(page).startsWith('<img src=x onerror=alert(1)> is '), line(page));
  assert.strictEqual(page.byId('creature-pause').hidden, false, 'a pause badge while paused');
  current.status = status({creature: {error: 'OSError: disk full'}});
  await poll(page);
  assert.ok(line(page).includes('could not be read') && line(page).includes('disk full'));
  assert.strictEqual(running(page).length, 0, 'nothing to animate');
  current.status = status({creature: undefined});
  await poll(page);
  assert.strictEqual(line(page), 'Waiting for the creature');
  current.status = status({creature: {species: 'blob', name: 'Logitling', born: 1700000000, progress: 5, lineage: null}, live: {state: 'sleeping', wake: 5}});
  await poll(page);
  assert.strictEqual(running(page).length, 1, 'a creature again: one timer');
  assert.strictEqual(page.byId('creature-name').textContent, 'Logitling');
}

async function happyCase() {
  const current = {status: status({journal: [{wake: 106, verdict: 'KEPT'}], live: {state: 'sleeping', wake: 106}})};
  const page = await openHome(current);
  assert.strictEqual(line(page), 'Tensorpuff is asleep (wake 106)', 'a page opened after a kept wake is not told it is news');
  current.status = status({journal: [{wake: 107, verdict: 'KEPT'}, {wake: 106, verdict: 'KEPT'}], live: {state: 'sleeping', wake: 107}});
  await poll(page);
  assert.strictEqual(line(page), 'Tensorpuff is happy: wake 107 kept a change');
  await poll(page);
  assert.strictEqual(line(page), 'Tensorpuff is asleep (wake 107)', 'happy for that poll only');
  current.status = status({journal: [{wake: 108, verdict: 'REVERTED'}], live: {state: 'sleeping', wake: 108}});
  await poll(page);
  assert.strictEqual(line(page), 'Tensorpuff is sad: wake 108 was reverted');
  current.status = status({mind: {base_url: 'http://127.0.0.1:1/v1', failing_since: 1700000000}});
  await poll(page);
  assert.ok(line(page).startsWith('Tensorpuff is sick') && line(page).includes('model server'), line(page));
}

async function motionCase() {
  const page = await openHome({status: status()});
  assert.strictEqual(running(page).length, 1);
  page.document.hidden = true;
  page.listeners.visibilitychange();
  assert.strictEqual(running(page).length, 0, 'a hidden tab runs no frame timer');
  assert.strictEqual(page.run('creatureTimer'), null);
  page.document.hidden = false;
  page.listeners.visibilitychange();
  assert.strictEqual(running(page).length, 1, 'a tab shown again runs one');
  page.listeners.visibilitychange();
  assert.strictEqual(running(page).length, 1, 'a second event starts no second timer');
  const calm = await openHome({status: status()}, {reducedMotion: true});
  assert.strictEqual(calm.timers.filter(timer => timer.ms < 1000).length, 0, 'reduced motion: no frame timer ever');
  assert.strictEqual(calm.byId('creature-sprite').getContext('2d').drawn, calm.run('creature.frames')[0], 'frame 0 stays');
}

(async () => {
  const cases = [growthCase, phaseCase, activityLoopsCase, formsCase, phaseLayersCase, performanceCase, doingCase, renderCase, lineageCase,
    evolveMomentCase, anniversaryCase, rotationCase, rareCase, textCase, happyCase, motionCase];
  for (const run of cases) {
    try { await run(); } catch (error) { error.message = run.name + ': ' + error.message; throw error; }
  }
  console.log('ok');
})().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


class CreatureScriptTests(unittest.TestCase):
    """The Home script against a stubbed page in node, with a fake canvas; skips where node is not installed."""

    def test_growth_forms_activities_lineage_moments_and_the_one_timer_behave(self) -> None:
        scripts = page_scripts(PAGE)
        self.assertEqual(sum("CREATURE_DATA" in script for script in scripts), 1, "one script holds the creature")
        payload = {"home": scripts, "species": list(SPECIES), "activities": list(ACTIVITIES), "adultNeed": ADULT_NEED}
        run_page_scripts(self, NODE_PAGE_STUB + CANVAS_STUB + CREATURE_CASES, payload)


PREVIEW_CASES = r"""
const page = openPage(payload.scripts, () => [200, {}]);
assert.strictEqual(page.byId('forms').children.length, payload.species * 8, 'every species: the egg and seven forms');
assert.strictEqual(page.byId('loops').children.length, payload.activities, 'every activity loop');
assert.strictEqual(page.timers.length, 1, 'one timer');
page.timers[0].handler();
console.log('ok');
"""


class CreaturePreviewTests(unittest.TestCase):
    def test_the_preview_page_is_written_and_shows_every_form_and_loop(self) -> None:
        spec = importlib.util.spec_from_file_location("creature_preview", Path(__file__).resolve().parent.parent / "tools" / "creature_preview.py")
        preview = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(preview)  # type: ignore[union-attr]
        out = temp_dir(self) / "preview.html"
        with mock.patch("sys.stdout", new_callable=io.StringIO) as printed:
            self.assertEqual(preview.main(["--out", str(out), "--lineage", "weaver", "--species", "owl"]), out)
        self.assertEqual(printed.getvalue().strip(), str(out.resolve()))
        page = out.read_text(encoding="utf-8")
        self.assertNotRegex(page, r"https?://", "nothing from outside")
        self.assertNotIn("innerHTML", page)
        payload = {"scripts": page_scripts(page), "species": len(SPECIES), "activities": len(ACTIVITIES)}
        run_page_scripts(self, NODE_PAGE_STUB + CANVAS_STUB + PREVIEW_CASES, payload)


if __name__ == "__main__":
    unittest.main()

"""P-46: the living pixel creature, the first card on Home. One creature per install, for life: its species (one of five)
and its name (a stem and an ending) are picked once by the core with `secrets`, kept in state/creature.json and carried
by /api/status. The Home script draws it as pixel art that moves like a GIF (one timer), grows over a long curve of
steps and phases from the wake count, and shows a mood taken from the status the page already polls. P-47 stretches
the curve to wake 50,000 and gives every phase past adult a layer of its own.
"""

from __future__ import annotations

import json
import re
import unittest
from collections.abc import Sequence
from unittest import mock

from org_helpers import FakeFence, FakeSandbox, ScriptedClient, fast_settings, make_project, make_runner, temp_dir
from test_org_dashboard import DashboardCase, write_history
from test_org_dashboard_journal import NODE_PAGE_STUB, page_scripts, run_page_scripts
from test_org_dashboard_owner import OwnerCase

from core.creature import ENDINGS, STEMS, load_creature
from core.creature_art import ART, GRID, KIT, POSES, SPECIES
from core.dashboard import build_status
from core.dashboard_pages import JOURNAL_PAGE, PAGE, SETTINGS_PAGE
from core.install import setup
from core.runner import Runner
from core.settings import OPTION_SPECS, Paths
from core.wake import ChatThread

LOG = "organism.creature"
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


def first_option(options: Sequence[str]) -> str:
    return options[0]


def last_option(options: Sequence[str]) -> str:
    return options[-1]


def new_runner_over(paths: Paths) -> Runner:
    """A new Runner, so a new Organism, over the folder an earlier one lived in."""
    return Runner(paths, fast_settings(paths), FakeSandbox(paths.root, paths.body), FakeFence(),
                  client_factory=lambda model, stop: ScriptedClient())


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


class CreatureStatusTests(DashboardCase):
    def status(self) -> dict[str, object]:
        return json.loads(self.request("GET", "/api/status")[1])

    def test_the_first_status_read_picks_the_creature_and_carries_it(self) -> None:
        self.assertFalse(self.org.paths.creature.exists())
        creature = self.status()["creature"]
        self.assertEqual(set(creature), {"species", "name", "born", "progress"})
        self.assertIn(creature["species"], SPECIES)
        self.assertTrue(self.org.paths.creature.is_file())
        self.assertEqual(self.status()["creature"], creature, "every poll shows the same creature")

    def test_progress_is_the_newest_wake_the_history_holds_and_only_goes_up(self) -> None:
        self.assertEqual(self.status()["creature"]["progress"], 0)
        write_history(self.org, range(1, 21))
        self.assertEqual(self.status()["creature"]["progress"], 20)
        write_history(self.org, range(1, 31), bad_after=4)
        self.assertEqual(self.status()["creature"]["progress"], 30, "a row without a wake number is no progress")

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
        self.assertIn(creature["name"], self.paths.creature.read_text(encoding="utf-8"))
        refused = self.send("GET", "/api/status")[2]
        self.assertNotIn(creature["name"], refused)
        self.assertNotIn("creature", refused)


class CreatureArtTests(unittest.TestCase):
    def test_every_species_has_one_grid_size_and_the_poses_it_needs(self) -> None:
        self.assertEqual(set(ART), set(SPECIES))
        for species, art in ART.items():
            self.assertEqual(len(art["poses"]), POSES, species)
            for pose in art["poses"]:
                self.assertEqual([len(row) for row in pose["rows"]], [GRID] * GRID, species)
            self.assertTrue(art["label"].strip(), species)

    def test_the_aura_data_fits_the_grid_and_loops_with_the_frames(self) -> None:
        loop = len(KIT["loops"]["idle"])
        rays = [point for ray in KIT["rays"] for point in ray]
        dust = [point for frame in KIT["dust"] for point in frame]
        for x, y in [*KIT["halo"], *KIT["stars"], *KIT["orbit"], *rays, *dust]:
            self.assertTrue(0 <= x < GRID and 0 <= y < GRID, (x, y))
        self.assertEqual(len(KIT["dust"]), loop, "the shock wave rolls once a loop")
        self.assertEqual(len(KIT["rays"]), 4, "a ray from each corner")
        self.assertEqual({len(ray) for ray in KIT["rays"]}, {5})
        self.assertEqual(len(KIT["stars"]) % 2, 0, "half the stars show first, all of them at the last phase")
        self.assertEqual(len({tuple(star) for star in KIT["stars"]}), len(KIT["stars"]), "no star twice")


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

    def test_the_card_is_compact_and_stacks_at_phone_width(self) -> None:
        height = int(re.search(r"\.creature-stage\{[^}]*?height:(\d+)px", PAGE).group(1))  # type: ignore[union-attr]
        self.assertTrue(100 <= height <= 148, height)
        self.assertRegex(PAGE, r"@media \(max-width:\d+px\)\{[^}]*\.creature\{[^}]*flex-direction:column")

    def test_the_creature_script_builds_no_markup_and_writes_the_name_as_text(self) -> None:
        script = self.creature_script()
        self.assertNotIn("innerHTML", script)
        self.assertIn("textContent", script)
        self.assertIn("visibilitychange", script)
        self.assertIn("prefers-reduced-motion", script)
        self.assertEqual(script.count("setInterval("), 1, "one timer")

    def creature_script(self) -> str:
        return next(script for script in page_scripts(PAGE) if "CREATURE_ART" in script)


CREATURE_CASES = r"""
const MOODS = ['idle', 'thinking', 'asleep', 'sick', 'happy'];
const PHASES = ['egg', 'hatchling', 'youngling', 'juvenile', 'adult', 'elder', 'sage', 'ancient', 'titan', 'mythic', 'celestial', 'astral', 'cosmic', 'radiant', 'eternal'];
const PHASE_WAKES = [1, 2, 8, 25, 80, 150, 300, 600, 1200, 2500, 5000, 10000, 20000, 35000, 50000];
const LAST_NEED = 50000;
const plain = value => JSON.parse(JSON.stringify(value));
const quote = value => JSON.stringify(value);
const status = (over = {}) => ({live: {state: 'sleeping', wake: 107, urge: 'IMPROVE'}, paused: false, journal: [],
  mind: {base_url: 'http://127.0.0.1:1/v1', failing_since: null}, creature: {species: 'blob', name: 'Tensorpuff', born: 1700000000, progress: 60}, ...over});
async function openHome(current, options) {
  const page = openPage(payload.home, () => [200, current.status], options);
  await settle();
  return page;
}
const running = page => page.timers.filter(timer => !timer.cleared && timer.ms < 1000);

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
  assert.ok(page.run('growthSize(' + steps + ')') <= 148 && page.run('growthSize(1)') >= 32, 'the sprite fits the card');
  for (let step = 2; step <= steps; step++) assert.ok(page.run('growthSize(' + step + ')') > page.run('growthSize(' + (step - 1) + ')'), 'grows at step ' + step);
}

async function phaseCase() {
  const page = await openHome({status: status()});
  const phases = plain(page.run('CREATURE_PHASES'));
  const steps = page.run('CREATURE_STEPS');
  const need = step => page.run('growthThreshold(' + step + ')');
  const adult = PHASES.indexOf('adult');
  assert.ok(phases.length >= 14, 'at least 14 phases, not ' + phases.length);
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
  const last = phases[phases.length - 1];
  assert.ok(last.from <= steps, 'the last phase starts at or before the last step');
  assert.strictEqual(name(steps), last.name);
  assert.strictEqual(name(0), 'egg');
  assert.ok(Math.ceil(need(phases[1].from)) <= 3, 'the egg hatches within the first 3 wakes');
}

async function framesCase() {
  const page = await openHome({status: status()});
  assert.deepStrictEqual(plain(page.run('Object.keys(CREATURE_ART).sort()')), [...payload.species].sort(), 'the art matches the species the core picks from');
  const fps = page.run('CREATURE_FPS');
  assert.ok(fps >= 4 && fps <= 8, 'frames a second: ' + fps);
  assert.deepStrictEqual(plain(page.run('CREATURE_MOODS')), MOODS);
  const frames = (species, mood) => plain(page.run('creatureFrames(' + quote(species) + ',' + quote(mood) + ')'));
  const filled = frame => frame.flatMap((row, y) => [...row].map((cell, x) => (cell === '.' ? '' : x + ',' + y)).filter(Boolean));
  for (const species of payload.species) {
    for (const mood of MOODS) {
      const loop = frames(species, mood);
      const where = species + ' ' + mood;
      assert.ok(loop.length >= 4, where + ' has at least 4 frames');
      assert.strictEqual(loop.length, page.run('CREATURE_LOOP'), where + ' loops as the drifting layers expect');
      assert.ok(new Set(loop.map(frame => frame.join('/'))).size >= 2, where + ' moves');
      const palette = plain(page.run('creaturePalette(' + quote(species) + ',' + quote(mood) + ')'));
      for (const frame of loop) {
        assert.deepStrictEqual(frame.map(row => row.length), Array(16).fill(16), where + ' is one grid size');
        for (const cell of frame.join('')) assert.ok(cell === '.' || palette[cell], where + ' has a colour for ' + cell);
      }
      assert.deepStrictEqual(plain(page.run('creatureFrame(' + quote(species) + ',' + quote(mood) + ',' + loop.length + ')')), loop[0], 'the loop wraps');
      if (mood !== 'idle') assert.notStrictEqual(loop[0].join('/'), frames(species, 'idle')[0].join('/'), where + ' looks unlike idle');
    }
  }
  const [first, ...others] = payload.species.map(species => new Set(filled(frames(species, 'idle')[0])));
  for (const other of others) assert.ok([...first].filter(cell => !other.has(cell)).length >= 6, 'the silhouettes differ');
}

async function sceneCase() {
  const page = await openHome({status: status()});
  const phases = plain(page.run('CREATURE_PHASES'));
  const lastStep = index => (phases[index + 1] ? phases[index + 1].from - 1 : page.run('CREATURE_STEPS'));
  const firstOf = phaseName => phases.find(phase => phase.name === phaseName).from;
  const scene = (species, mood, step) => plain(page.run('creatureScene(' + quote(species) + ',' + quote(mood) + ',0,' + step + ')')).join('/');
  for (const species of payload.species) {
    for (const mood of MOODS) {
      phases.slice(1).forEach(phase => assert.notStrictEqual(scene(species, mood, phase.from), scene(species, mood, phase.from - 1), species + ' ' + mood + ' gains something at ' + phase.name));
    }
    phases.slice(1).forEach((phase, offset) => assert.strictEqual(scene(species, 'idle', phase.from), scene(species, 'idle', lastStep(offset + 1)), species + ' keeps its look over ' + phase.name));
    assert.ok(!/e/.test(scene(species, 'idle', 1)), species + ' egg has no eyes');
    assert.ok(/e/.test(scene(species, 'idle', phases[1].from)), species + ' hatchling has eyes');
    assert.ok(!/y/.test(scene(species, 'idle', firstOf('titan'))) && /y/.test(scene(species, 'idle', firstOf('mythic'))), species + ' the crown comes with the mythic phase');
    assert.notStrictEqual(scene(species, 'idle', 1), scene(species, 'idle', 2), species + ' the egg cracks before it hatches');
  }
}

async function evolveCase() {
  const page = await openHome({status: status()});
  const phases = plain(page.run('CREATURE_PHASES'));
  const adult = PHASES.indexOf('adult');
  const loop = page.run('CREATURE_LOOP');
  const scene = (species, mood, index, step) => plain(page.run('creatureScene(' + quote(species) + ',' + quote(mood) + ',' + index + ',' + step + ')'));
  for (const species of payload.species) {
    const palette = plain(page.run('creaturePalette(' + quote(species) + ', "idle")'));
    for (const mood of MOODS) {
      for (let at = adult + 1; at < phases.length; at++) {
        for (let index = 0; index < loop; index++) {
          const now = scene(species, mood, index, phases[at].from).join('/');
          const before = scene(species, mood, index, phases[at - 1].from).join('/');
          assert.notStrictEqual(now, before, species + ' ' + mood + ' frame ' + index + ' looks the same at ' + phases[at].name + ' as at ' + phases[at - 1].name);
        }
      }
    }
    for (const phase of phases) for (let index = 0; index < loop; index++) {
      const cells = scene(species, 'idle', index, phase.from);
      assert.deepStrictEqual(cells.map(row => row.length), Array(16).fill(16), species + ' ' + phase.name + ' is one grid size');
      for (const cell of cells.join('')) assert.ok(cell === '.' || palette[cell], species + ' ' + phase.name + ' has a colour for ' + cell);
    }
  }
}

async function paletteCase() {
  const page = await openHome({status: status()});
  const palette = (mood, phase, index) => plain(page.run('creaturePalette("blob", ' + quote(mood) + ', ' + quote(phase) + ', ' + index + ')'));
  const plainPalette = palette('idle', '', 0);
  for (const phase of PHASES.slice(0, PHASES.indexOf('radiant'))) assert.deepStrictEqual(palette('idle', phase, 0), plainPalette, phase + ' keeps its own colours');
  assert.notStrictEqual(palette('idle', 'radiant', 0).b, plainPalette.b, 'radiant is brighter');
  assert.deepStrictEqual(palette('idle', 'radiant', 0), palette('idle', 'radiant', 1), 'radiant holds one colour');
  const body = [0, 1, 2, 3].map(index => palette('idle', 'eternal', index).b);
  assert.strictEqual(new Set(body).size, 4, 'eternal shimmers through four colours: ' + body);
  assert.strictEqual(palette('idle', 'eternal', 0).e, plainPalette.e, 'the eyes keep their colour');
  assert.notStrictEqual(palette('sick', 'eternal', 0).b, palette('idle', 'eternal', 0).b, 'a sick one is still tinted');
}

async function moodCase() {
  const page = await openHome({status: status()});
  const mood = (over, seen) => page.run('creatureMood(' + quote(status(over)) + ',' + quote(seen) + ')');
  const kept = (wake, verdict) => ({journal: [{wake, verdict}], live: {state: 'sleeping', wake}});
  assert.strictEqual(mood({live: {state: 'waking', wake: 108}}), 'thinking');
  assert.strictEqual(mood({live: {state: 'sleeping', wake: 107}}), 'asleep');
  assert.strictEqual(mood({live: {state: 'resting', wake: 107}}), 'asleep');
  for (const state of ['starting', 'stopped', 'waiting for the model node', 'paused: quarantine over its limit', '']) assert.strictEqual(mood({live: {state}}), 'idle', state);
  assert.strictEqual(mood({paused: true, live: {state: 'waking', wake: 108}}), 'idle', 'paused is idle');
  assert.strictEqual(mood({mind: {failing_since: 1700000000}, live: {state: 'waking'}}), 'sick');
  assert.strictEqual(mood({mind: {failing_since: 1700000000}, paused: true}), 'sick', 'a server that does not answer is sick, paused or not');
  assert.strictEqual(mood({mind: {failing_since: null}}), 'asleep');
  assert.strictEqual(mood({mind: undefined}), 'asleep', 'an older status without mind');
  assert.strictEqual(mood(kept(108, 'KEPT'), 107), 'happy', 'the last wake kept a change');
  assert.strictEqual(mood(kept(108, 'KEPT'), 108), 'asleep', 'happy for that poll only');
  assert.strictEqual(mood(kept(108, 'KEPT'), undefined), 'asleep', 'the first poll of a page is no news');
  assert.strictEqual(mood(kept(108, 'REVERTED'), 107), 'asleep');
  assert.strictEqual(mood(kept('seven', 'KEPT'), 107), 'asleep');
  assert.strictEqual(mood({...kept(108, 'KEPT'), live: {state: 'waking', wake: 109}}, 107), 'happy', 'happy beats thinking for that poll');
  assert.strictEqual(mood({...kept(108, 'KEPT'), paused: true}, 107), 'idle');
  assert.strictEqual(mood({...kept(108, 'KEPT'), mind: {failing_since: 1700000000}}, 107), 'sick');
}

async function renderCase() {
  const current = {status: status({live: {state: 'waking', wake: 107}})};
  const page = await openHome(current);
  const text = id => page.byId(id).textContent;
  const step = page.run('growthStep(60)');
  const phase = page.run('growthPhase(' + step + ').name');
  assert.strictEqual(text('creature-name'), 'Tensorpuff');
  assert.strictEqual(text('creature-line'), 'Tensorpuff is thinking (wake 107)');
  assert.strictEqual(text('creature-species'), page.run('CREATURE_ART.blob.label'));
  assert.strictEqual(text('creature-step'), 'Step ' + step + ' of ' + page.run('CREATURE_STEPS'));
  assert.strictEqual(text('creature-phase').toLowerCase(), phase);
  const label = page.byId('creature-card').attrs['aria-label'];
  assert.ok([text('creature-name'), phase, 'thinking'].every(word => label.includes(word)), label);
  const sprite = page.byId('creature-sprite');
  const loop = plain(page.run('creatureFrames("blob", "thinking")')).length;
  const shown = () => sprite.children.map(group => group.attrs.visibility).indexOf('visible');
  assert.strictEqual(sprite.children.length, loop, 'one pre-rendered group a frame');
  assert.deepStrictEqual([shown(), sprite.children.filter(group => group.attrs.visibility === 'visible').length], [0, 1]);
  assert.strictEqual(sprite.style.width, page.run('growthSize(' + step + ')') + 'px');
  const [timer, ...rest] = running(page);
  assert.strictEqual(rest.length, 0, 'one frame timer');
  assert.ok(timer.ms >= 125 && timer.ms <= 250, 'four to eight frames a second: ' + timer.ms);
  timer.handler();
  assert.strictEqual(shown(), 1, 'the timer swaps the frame');
  for (let tick = 0; tick < loop - 1; tick++) timer.handler();
  assert.strictEqual(shown(), 0, 'the loop comes round');
  assert.strictEqual(page.byId('creature-pause').hidden, true);
  for (let poll = 0; poll < 4; poll++) { page.run('refresh()'); await settle(); }
  assert.strictEqual(running(page).length, 1, 'polling never starts a second timer');
}

async function textCase() {
  const current = {status: status({creature: {species: 'owl', name: '<img src=x onerror=alert(1)>', born: 1, progress: 0}, paused: true})};
  const page = await openHome(current);
  assert.strictEqual(page.byId('creature-name').textContent, '<img src=x onerror=alert(1)>');
  assert.strictEqual(page.byId('creature-name').children.length, 0);
  assert.ok(page.byId('creature-line').textContent.startsWith('<img src=x onerror=alert(1)> is '), page.byId('creature-line').textContent);
  assert.strictEqual(page.byId('creature-pause').hidden, false, 'a pause badge while paused');
  current.status = status({creature: {error: 'OSError: disk full'}});
  page.run('refresh()');
  await settle();
  assert.ok(page.byId('creature-line').textContent.includes('could not be read') && page.byId('creature-line').textContent.includes('disk full'));
  assert.strictEqual(running(page).length, 0, 'nothing to animate');
  current.status = status({creature: undefined});
  page.run('refresh()');
  await settle();
  assert.strictEqual(page.byId('creature-line').textContent, 'Waiting for the creature');
  current.status = status({creature: {species: 'blob', name: 'Logitling', born: 1700000000, progress: 5}, live: {state: 'sleeping', wake: 5}});
  page.run('refresh()');
  await settle();
  assert.strictEqual(running(page).length, 1, 'a creature again: one timer');
  assert.strictEqual(page.byId('creature-name').textContent, 'Logitling');
}

async function happyCase() {
  const current = {status: status({journal: [{wake: 106, verdict: 'KEPT'}], live: {state: 'sleeping', wake: 106}})};
  const page = await openHome(current);
  const line = () => page.byId('creature-line').textContent;
  assert.strictEqual(line(), 'Tensorpuff is asleep (wake 106)', 'a page opened after a kept wake is not told it is news');
  current.status = status({journal: [{wake: 107, verdict: 'KEPT'}, {wake: 106, verdict: 'KEPT'}], live: {state: 'sleeping', wake: 107}});
  page.run('refresh()');
  await settle();
  assert.ok(line().startsWith('Tensorpuff is happy'), line());
  page.run('refresh()');
  await settle();
  assert.strictEqual(line(), 'Tensorpuff is asleep (wake 107)', 'happy for that poll only');
  current.status = status({mind: {base_url: 'http://127.0.0.1:1/v1', failing_since: 1700000000}});
  page.run('refresh()');
  await settle();
  assert.ok(line().startsWith('Tensorpuff is sick') && line().includes('model server'), line());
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
  const sprite = calm.byId('creature-sprite');
  assert.strictEqual(sprite.children.map(group => group.attrs.visibility).indexOf('visible'), 0, 'frame 0 stays');
}

(async () => {
  for (const run of [growthCase, phaseCase, framesCase, sceneCase, evolveCase, paletteCase, moodCase, renderCase, textCase, happyCase, motionCase]) {
    try { await run(); } catch (error) { error.message = run.name + ': ' + error.message; throw error; }
  }
  console.log('ok');
})().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


class CreatureScriptTests(unittest.TestCase):
    """The Home script against a stubbed page in node; skips where node is not installed."""

    def test_growth_phases_frames_moods_and_the_one_timer_behave(self) -> None:
        scripts = page_scripts(PAGE)
        self.assertEqual(sum("CREATURE_ART" in script for script in scripts), 1, "one script holds the creature")
        run_page_scripts(self, NODE_PAGE_STUB + CREATURE_CASES, {"home": scripts, "species": list(SPECIES)})


if __name__ == "__main__":
    unittest.main()

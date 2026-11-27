"""The creature card on the Home page (P-46): its markup, its style and its script, drawn from core.creature_art.

The card is the first thing in Home's grid. The script draws pixel art as SVG: each frame of the current mood loop is
one pre-rendered group of rects and one timer (CREATURE_FPS frames a second) shows them in turn. The timer stops while
the tab is hidden and never starts for a visitor who asked for less motion, who sees frame 0. The creature grows with
the wake count over CREATURE_STEPS steps (P-47: the last at wake GROWTH_LAST_NEED): growthThreshold is the whole curve,
each step needing GROWTH_RATIO times the progress of the one before, the ratio solved once at load so the last step
lands on GROWTH_LAST_NEED. Every phase past adult adds a layer (CREATURE_AURAS) that paints only the empty cells around
the body, front to back. Its mood comes from the status Home already polls (creatureMood), so nothing new is polled.
Text from the server (the name) reaches the page through textContent only.
"""

from __future__ import annotations

import json

from core.creature_art import ART, KIT

CREATURE_CARD = (
    '<div class="card creature span-all" id="creature-card" role="img" aria-label="Your creature is on its way">'
    '<div class="creature-stage"><svg id="creature-sprite" class="creature-sprite" viewBox="0 0 16 16" '
    'shape-rendering="crispEdges" aria-hidden="true"></svg></div>'
    '<div class="creature-info"><div class="creature-title"><span id="creature-name" class="creature-name"></span>'
    '<span id="creature-species" class="chip info" hidden></span><span id="creature-pause" class="badge" hidden>Paused</span></div>'
    '<p id="creature-line" class="creature-line">Waiting for the creature</p>'
    '<div class="creature-growth"><span id="creature-step" class="mono"></span><span id="creature-phase" class="chip live" hidden></span></div>'
    '<div class="meter thin" aria-hidden="true"><span id="creature-bar-fill"></span></div>'
    '<p id="creature-next" class="caption"></p></div></div>\n'
)

CREATURE_STYLE = r"""<style>
.creature{flex-direction:row;align-items:center;gap:20px}
.creature-stage{flex:none;display:flex;align-items:flex-end;justify-content:center;width:152px;height:136px;padding:4px;
  border-radius:var(--radius-small);border:1px solid var(--hairline);
  background:radial-gradient(64px 9px at 50% 96%,rgba(0,0,0,.45),transparent 72%),rgba(255,255,255,.015)}
.creature-sprite{display:block;width:40px;height:40px}
.creature-info{display:flex;flex-direction:column;gap:6px;min-width:0;flex:1}
.creature-title{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.creature-name{font:650 22px/1.2 var(--sans);letter-spacing:-.01em;overflow-wrap:anywhere}
.creature-line{font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.creature-growth{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13px}
.creature .meter{max-width:360px}
#creature-bar-fill{width:0;--tone:var(--violet)}
@media (max-width:640px){
  .creature{flex-direction:column;align-items:stretch;gap:8px}
  .creature-stage{width:100%}
}
</style>"""

CREATURE_SCRIPT = r"""<script>
'use strict';
const CREATURE_ART = @@ART@@;
const CREATURE_KIT = @@KIT@@;
const CREATURE_MOODS = ['idle', 'thinking', 'asleep', 'sick', 'happy'];
const CREATURE_CELLS = 16;
const CREATURE_FPS = 6;
const CREATURE_LOOP = 4;  // frames in every mood loop: the layers that drift repeat after this many
const CREATURE_STEPS = 80;
const GROWTH_FIRST_NEED = 1;  // progress that lifts the creature from step 1 to step 2
const GROWTH_LAST_NEED = 50000;  // progress that lifts it to the last step
const GROWTH_RATIO = growthSolveRatio();  // each step needs this much more than the one before (about 1.1159 for 80 steps)
const CREATURE_SIZE_MIN = 40;
const CREATURE_SIZE_MAX = 124;
/* where each phase begins on the curve, about wake 2, 8, 25, 80, 150, 300, 600, 1200, 2500, 5000, 10000, 20000, 35000, 50000 */
const CREATURE_PHASES = [
  {name: 'egg', from: 1}, {name: 'hatchling', from: 3}, {name: 'youngling', from: 7}, {name: 'juvenile', from: 13},
  {name: 'adult', from: 22}, {name: 'elder', from: 28}, {name: 'sage', from: 34}, {name: 'ancient', from: 40},
  {name: 'titan', from: 46}, {name: 'mythic', from: 53}, {name: 'celestial', from: 59}, {name: 'astral', from: 65},
  {name: 'cosmic', from: 72}, {name: 'radiant', from: 77}, {name: 'eternal', from: 80},
];
const CREATURE_RAY_LENGTHS = [2, 3, 4, 3];  // how far each radiant ray reaches, per frame
const CREATURE_IRIS = ['#ff9ad5', '#8ff0e4', '#b48cff', '#f5d76e'];  // the eternal's body colour, per frame
const CREATURE_ASLEEP_STATES = new Set(['sleeping', 'resting']);
const CREATURE_WORDS = {idle: 'idle', thinking: 'thinking', asleep: 'asleep', sick: 'sick', happy: 'happy'};
const CREATURE_COLOURS = {e: '#0a0d14', w: '#e7ecf5', p: '#ff6b6b', y: '#f5b84a', z: '#5b9dff', q: '#e7ecf5', m: '#b48cff', g: '#3dd6c6', G: '#3dd6c6',
  S: '#c9d3e6', T: '#8a96ab', U: '#e7ecf5', c: '#33405a', s: '#3dd6c6',
  o: '#fff1b8', O: '#fff1b8', n: '#cfe3ff', u: '#a8b4c8', v: '#b48cff'};
const CREATURE_OPACITY = {g: 0.55, G: 0.25, O: 0.6, v: 0.3};
const CREATURE_TINTS = {sick: ['#a3b86c', 0.5], asleep: ['#0a0d14', 0.25]};
const CREATURE_UNTINTED = 'ewzq';
const creature = {key: '', groups: [], frame: 0, seenWake: undefined};
let creatureTimer = null;

/* ---------- growth: the whole curve is growthThreshold ---------- */

function growthCurve(step, ratio) {
  return GROWTH_FIRST_NEED * (Math.pow(ratio, step - 1) - 1) / (ratio - 1);
}

/* the need of the last step is GROWTH_FIRST_NEED * (r^(steps - 1) - 1) / (r - 1) and only grows with r, so halve the range
   until it meets GROWTH_LAST_NEED; low never passes it, so the last step is reached at that wake and not one later */
function growthSolveRatio() {
  let low = 1 + 1e-9;
  let high = 2;
  for (let round = 0; round < 80; round++) {
    const middle = (low + high) / 2;
    if (growthCurve(CREATURE_STEPS, middle) <= GROWTH_LAST_NEED) low = middle;
    else high = middle;
  }
  return low;
}

function growthThreshold(step) {
  return growthCurve(step, GROWTH_RATIO);
}

function growthStep(progress) {
  if (!isNumber(progress)) return 1;
  let step = 1;
  while (step < CREATURE_STEPS && progress >= growthThreshold(step + 1)) step++;
  return step;
}

function growthPhase(step) {
  let found = 0;
  CREATURE_PHASES.forEach((phase, index) => { if (step >= phase.from) found = index; });
  return {index: found, name: CREATURE_PHASES[found].name};
}

function growthSize(step) {
  const reached = Math.max(1, Math.min(CREATURE_STEPS, step));
  return Math.round(CREATURE_SIZE_MIN + (CREATURE_SIZE_MAX - CREATURE_SIZE_MIN) * (reached - 1) / (CREATURE_STEPS - 1));
}

function growthBar(progress, step) {
  if (step >= CREATURE_STEPS) return 1;
  const from = growthThreshold(step);
  return Math.max(0, Math.min(1, (progress - from) / (growthThreshold(step + 1) - from)));
}

/* ---------- mood ---------- */

function creaturePaused(status) {
  return Boolean(status.paused) || String((status.live || {}).state || '').startsWith('paused');
}

function creatureNewsWake(status, seenWake) {
  const last = (status.journal || [])[0];
  const news = Boolean(last) && last.verdict === 'KEPT' && isNumber(last.wake) && isNumber(seenWake) && last.wake > seenWake;
  return news ? last.wake : null;
}

function creatureMood(status, seenWake) {
  if (isNumber((status.mind || {}).failing_since)) return 'sick';
  if (creaturePaused(status)) return 'idle';
  if (creatureNewsWake(status, seenWake) !== null) return 'happy';
  const state = String((status.live || {}).state || '');
  if (state === 'waking') return 'thinking';
  return CREATURE_ASLEEP_STATES.has(state) ? 'asleep' : 'idle';
}

/* ---------- drawing the cells ---------- */

function creatureCells() {
  return Array.from({length: CREATURE_CELLS}, () => Array(CREATURE_CELLS).fill('.'));
}

function creatureStamp(cells, rows, x, y) {
  rows.forEach((row, down) => {
    [...row].forEach((cell, across) => {
      const target = cells[y + down];
      if (cell !== '.' && target && target[x + across] !== undefined) target[x + across] = cell;
    });
  });
}

function creatureDots(cells, dots, dx, dy) {
  dots.forEach(([x, y, cell]) => creatureStamp(cells, [cell], x + dx, y + dy));
}

function creatureTurn(mood, index) {
  const loop = CREATURE_KIT.loops[mood];
  return loop[index % loop.length];
}

function creatureFace(cells, art, pose, turn) {
  art.eyes.forEach(([x, y]) => creatureStamp(cells, CREATURE_KIT.eyes[turn.eyes], x + pose.dx, y + pose.dy));
  if (art.mouth) creatureStamp(cells, CREATURE_KIT.mouths[turn.mouth], art.mouth[0] + pose.dx, art.mouth[1] + pose.dy);
}

function creaturePhaseIndex(name) {
  return CREATURE_PHASES.findIndex(phase => phase.name === name);
}

function creatureGrown(phase, name) {
  return phase >= creaturePhaseIndex(name);
}

function creatureFeatures(cells, art, pose, phase, index) {
  const at = ([x, y]) => [x + pose.dx, y + pose.dy];
  if (creatureGrown(phase, 'youngling')) creatureStamp(cells, art.crest.frames[index % art.crest.frames.length], ...at(art.crest.at));
  if (creatureGrown(phase, 'juvenile')) creatureDots(cells, art.marks, pose.dx, pose.dy);
}

function creatureBody(art, turn, phase, index) {
  const pose = art.poses[turn.pose];
  const cells = creatureCells();
  creatureStamp(cells, pose.rows, 0, 0);
  creatureFeatures(cells, art, pose, phase, index);
  creatureFace(cells, art, pose, turn);
  if (creatureGrown(phase, 'elder')) creatureDots(cells, art.gem, pose.dx, pose.dy);
  if (creatureGrown(phase, 'mythic')) creatureStamp(cells, art.crown.rows, art.crown.at[0] + pose.dx, art.crown.at[1] + pose.dy);
  return cells;
}

function creatureEgg(index, cracked) {
  const egg = CREATURE_KIT.egg[index % CREATURE_KIT.egg.length];
  const cells = creatureCells();
  creatureStamp(cells, egg.rows, 0, 0);
  if (cracked) creatureDots(cells, CREATURE_KIT.crack, egg.dx, egg.dy);
  return cells;
}

/* ---------- the layers past adult: each paints only the empty cells around the body ---------- */

function creaturePaint(scene, points, key) {
  points.forEach(([x, y]) => {
    if (scene.cells[y] && scene.cells[y][x] === '.') scene.cells[y][x] = key;
  });
}

function creatureSpread(mask) {
  const touches = (x, y) => Boolean(mask[y] && mask[y][x]);
  return mask.map((row, y) => row.map((on, x) => on || touches(x - 1, y) || touches(x + 1, y) || touches(x, y - 1) || touches(x, y + 1)));
}

function creatureEdge(inner, outer) {
  const points = [];
  outer.forEach((row, y) => row.forEach((on, x) => { if (on && !inner[y][x]) points.push([x, y]); }));
  return points;
}

function creatureGlow(scene) {
  creaturePaint(scene, creatureEdge(scene.body, creatureSpread(scene.body)), scene.index % 2 ? 'G' : 'g');
}

function creatureOuterGlow(scene) {
  const near = creatureSpread(scene.body);
  creaturePaint(scene, creatureEdge(near, creatureSpread(near)), scene.index % 2 ? 'g' : 'G');
}

function creatureOrbit(scene) {
  const orbit = CREATURE_KIT.orbit;
  [0, 2].forEach(shift => creatureStamp(scene.cells, ['q'], ...orbit[(scene.index + shift) % orbit.length]));
}

function creatureDust(scene) {
  creaturePaint(scene, CREATURE_KIT.dust[scene.index % CREATURE_KIT.dust.length], 'u');
}

function creatureHalo(scene) {
  CREATURE_KIT.halo.forEach((point, at) => creaturePaint(scene, [point], (scene.index + at) % CREATURE_LOOP ? 'O' : 'o'));
}

function creatureStars(scene) {
  const stars = CREATURE_KIT.stars;
  const shown = creatureGrown(scene.phase, 'eternal') ? stars : stars.slice(0, stars.length / 2);
  creaturePaint(scene, shown.filter((star, at) => (scene.index + at) % CREATURE_LOOP < CREATURE_LOOP - 1), 'n');
}

function creatureRays(scene) {
  const length = CREATURE_RAY_LENGTHS[scene.index % CREATURE_RAY_LENGTHS.length];
  CREATURE_KIT.rays.forEach(ray => creaturePaint(scene, ray.slice(0, length), 'O'));
}

function creatureNebula(scene) {
  const dots = [];
  scene.cells.forEach((row, y) => row.forEach((cell, x) => { if ((x + 2 * y + scene.index) % CREATURE_LOOP === 0) dots.push([x, y]); }));
  creaturePaint(scene, dots, 'v');
}

/* front to back, so a layer never covers one before it; each begins with the phase it is named for */
const CREATURE_AURAS = [
  ['ancient', creatureOrbit], ['radiant', creatureRays], ['titan', creatureDust], ['celestial', creatureHalo],
  ['astral', creatureStars], ['adult', creatureGlow], ['sage', creatureOuterGlow], ['cosmic', creatureNebula],
];

function creatureAura(cells, index, phase) {
  const body = cells.map(row => row.map(cell => cell !== '.'));
  const scene = {cells: cells, body: body, index: index, phase: phase};
  CREATURE_AURAS.forEach(([name, draw]) => { if (creatureGrown(phase, name)) draw(scene); });
}

function creatureExtras(cells, turn, index) {
  if (!turn.extra) return;
  const frames = CREATURE_KIT.extras[turn.extra];
  frames[index % frames.length].forEach(patch => creatureStamp(cells, patch.rows, ...patch.at));
}

function creatureCompose(species, mood, index, phase, step) {
  const art = CREATURE_ART[species];
  const turn = creatureTurn(mood, index);
  const cracked = step >= CREATURE_PHASES[1].from - 1;
  const cells = phase === 0 ? creatureEgg(index, cracked) : creatureBody(art, turn, phase, index);
  creatureAura(cells, index, phase);
  creatureExtras(cells, turn, index);
  return cells.map(row => row.join(''));
}

function creatureFrame(species, mood, index) {
  return creatureCompose(species, mood, index, 1, CREATURE_PHASES[1].from);
}

function creatureFrames(species, mood) {
  return CREATURE_KIT.loops[mood].map((turn, index) => creatureFrame(species, mood, index));
}

function creatureScene(species, mood, index, step) {
  return creatureCompose(species, mood, index, growthPhase(step).index, step);
}

/* ---------- colours ---------- */

function mixColour(from, to, amount) {
  const parts = colour => [1, 3, 5].map(at => parseInt(colour.slice(at, at + 2), 16));
  const mixed = parts(from).map((value, at) => Math.round(value + (parts(to)[at] - value) * amount));
  return '#' + mixed.map(value => value.toString(16).padStart(2, '0')).join('');
}

function creatureTint(palette, tint) {
  if (!tint) return;
  for (const [cell, colour] of Object.entries(palette)) {
    if (!CREATURE_UNTINTED.includes(cell)) palette[cell] = mixColour(colour, tint[0], tint[1]);
  }
}

/* the last phases shift the colours: the radiant is brighter, the eternal shimmers through CREATURE_IRIS a frame at a time */
function creatureShift(phaseName, index) {
  if (phaseName === 'radiant') return ['#ffffff', 0.22];
  if (phaseName === 'eternal') return [CREATURE_IRIS[index % CREATURE_IRIS.length], 0.3];
  return null;
}

function creaturePalette(species, mood, phaseName = '', index = 0) {
  const palette = Object.assign({}, CREATURE_COLOURS, CREATURE_ART[species].palette);
  creatureTint(palette, creatureShift(phaseName, index));
  creatureTint(palette, CREATURE_TINTS[mood]);
  return palette;
}

function creatureGroup(rows, palette) {
  const group = svgEl('g', {visibility: 'hidden'});
  rows.forEach((row, y) => {
    for (const run of row.matchAll(/([^.])\1*/g)) {
      const rect = svgEl('rect', {x: run.index, y: y, width: run[0].length, height: 1, fill: palette[run[1]]});
      if (CREATURE_OPACITY[run[1]]) rect.setAttribute('fill-opacity', CREATURE_OPACITY[run[1]]);
      group.append(rect);
    }
  });
  return group;
}

/* ---------- the one timer ---------- */

function creatureCalm() {
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function creatureSetFrame(index) {
  if (!creature.groups.length) return;
  creature.groups[creature.frame].setAttribute('visibility', 'hidden');
  creature.frame = index;
  creature.groups[index].setAttribute('visibility', 'visible');
}

function creatureTick() {
  if (creature.groups.length > 1) creatureSetFrame((creature.frame + 1) % creature.groups.length);
}

function creatureSyncTimer() {
  const calm = creatureCalm();
  if (calm) creatureSetFrame(0);
  const wanted = creature.groups.length > 1 && !document.hidden && !calm;
  if (wanted && creatureTimer === null) creatureTimer = setInterval(creatureTick, Math.round(1000 / CREATURE_FPS));
  if (!wanted && creatureTimer !== null) {
    clearInterval(creatureTimer);
    creatureTimer = null;
  }
}

document.addEventListener('visibilitychange', creatureSyncTimer);

/* ---------- the card ---------- */

function creatureView(status, seenWake) {
  const panel = status.creature;
  const step = growthStep(panel.progress);
  const live = status.live || {};
  const news = creatureNewsWake(status, seenWake);
  return {
    species: panel.species, name: String(panel.name), born: panel.born, progress: isNumber(panel.progress) ? panel.progress : 0, step: step,
    phase: growthPhase(step).name, mood: creatureMood(status, seenWake), paused: creaturePaused(status),
    wake: isNumber(live.wake) && live.wake > 0 ? live.wake : 0, kept: news === null ? 0 : news,
  };
}

function creatureLine(view) {
  const wake = view.wake ? ' (wake ' + view.wake + ')' : '';
  const lines = {
    thinking: view.name + ' is thinking' + wake,
    asleep: view.name + ' is asleep' + wake,
    sick: view.name + ' is sick: the model server does not answer' + wake,
    happy: view.name + ' is happy: wake ' + view.kept + ' kept a change',
  };
  return lines[view.mood] || (view.name + (view.wake ? ' is idle' + wake : ' is waiting for its first wake'));
}

function creatureLabel(view, speciesLabel) {
  const paused = view.paused ? ', paused' : '';
  return view.name + ', a ' + view.phase + ' ' + speciesLabel + ', is ' + CREATURE_WORDS[view.mood] + paused + '. Step ' + view.step + ' of ' + CREATURE_STEPS + '.';
}

function creatureNextLine(view) {
  if (view.step >= CREATURE_STEPS) return 'Fully grown';
  const left = Math.ceil(growthThreshold(view.step + 1) - view.progress);
  return plural(left, 'more wake', 'more wakes') + ' to step ' + (view.step + 1);
}

function creatureTexts(view, speciesLabel) {
  byId('creature-name').textContent = view.name;
  byId('creature-name').title = isNumber(view.born) ? 'Born ' + new Date(view.born * 1000).toLocaleDateString() : '';
  byId('creature-species').textContent = speciesLabel;
  byId('creature-species').hidden = false;
  byId('creature-pause').hidden = !view.paused;
  byId('creature-line').textContent = creatureLine(view);
  byId('creature-step').textContent = 'Step ' + view.step + ' of ' + CREATURE_STEPS;
  byId('creature-phase').textContent = sentence(view.phase);
  byId('creature-phase').hidden = false;
  byId('creature-next').textContent = creatureNextLine(view);
  byId('creature-bar-fill').style.width = (growthBar(view.progress, view.step) * 100).toFixed(1) + '%';
  byId('creature-card').setAttribute('aria-label', creatureLabel(view, speciesLabel));
}

function creatureSprite(view) {
  const loop = CREATURE_KIT.loops[view.mood];
  creature.groups = loop.map((turn, index) => creatureGroup(creatureScene(view.species, view.mood, index, view.step),
    creaturePalette(view.species, view.mood, view.phase, index)));
  creature.frame = 0;
  const sprite = byId('creature-sprite');
  sprite.replaceChildren(...creature.groups);
  sprite.style.width = growthSize(view.step) + 'px';
  sprite.style.height = growthSize(view.step) + 'px';
  creatureSetFrame(0);
}

function creatureNote(text) {
  creature.key = '';
  creature.groups = [];
  creature.frame = 0;
  byId('creature-sprite').replaceChildren();
  for (const id of ['creature-species', 'creature-pause', 'creature-phase']) byId(id).hidden = true;
  for (const id of ['creature-name', 'creature-step', 'creature-next']) byId(id).textContent = '';
  byId('creature-line').textContent = text;
  byId('creature-card').setAttribute('aria-label', text);
  creatureSyncTimer();
}

function creatureDraw(status) {
  const panel = status.creature;
  if (!panel) return creatureNote('Waiting for the creature');
  if (panel.error) return creatureNote('The creature could not be read: ' + panel.error);
  if (!CREATURE_ART[panel.species]) return creatureNote('The creature is a species this page does not know: ' + panel.species);
  const view = creatureView(status, creature.seenWake);
  const last = (status.journal || [])[0];
  creature.seenWake = Math.max(creature.seenWake || 0, last && isNumber(last.wake) ? last.wake : 0);
  const key = Object.values(view).join('|');
  if (key !== creature.key) {
    creature.key = key;
    creatureTexts(view, CREATURE_ART[view.species].label);
    creatureSprite(view);
  }
  creatureSyncTimer();
}

function renderCreature(status) {
  try {
    creatureDraw(status);
  } catch (error) {
    creatureNote('The creature could not be drawn: ' + error.message);
  }
}
</script>""".replace("@@ART@@", json.dumps(ART, separators=(",", ":"))).replace("@@KIT@@", json.dumps(KIT, separators=(",", ":")))

"""The creature card on the Home page (P-46): its markup, its style and its script, drawn from core.creature_art.

The card is the first thing in Home's grid. The script draws pixel art as SVG: each frame of the current mood loop is
one pre-rendered group of rects and one timer (CREATURE_FPS frames a second) shows them in turn. The timer stops while
the tab is hidden and never starts for a visitor who asked for less motion, who sees frame 0. The creature grows with
the wake count over CREATURE_STEPS steps: growthThreshold is the whole curve, each step needing GROWTH_RATIO times the
progress of the one before. Its mood comes from the status Home already polls (creatureMood), so nothing new is polled.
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
const CREATURE_STEPS = 52;
const GROWTH_FIRST_NEED = 1;
const GROWTH_RATIO = 1.15;
const CREATURE_SIZE_MIN = 40;
const CREATURE_SIZE_MAX = 124;
const CREATURE_PHASES = [
  {name: 'egg', from: 1}, {name: 'hatchling', from: 3}, {name: 'youngling', from: 8}, {name: 'juvenile', from: 14},
  {name: 'adult', from: 21}, {name: 'elder', from: 30}, {name: 'ancient', from: 39}, {name: 'mythic', from: 47},
];
const CREATURE_ASLEEP_STATES = new Set(['sleeping', 'resting']);
const CREATURE_WORDS = {idle: 'idle', thinking: 'thinking', asleep: 'asleep', sick: 'sick', happy: 'happy'};
const CREATURE_COLOURS = {e: '#0a0d14', w: '#e7ecf5', p: '#ff6b6b', y: '#f5b84a', z: '#5b9dff', q: '#e7ecf5', m: '#b48cff', g: '#3dd6c6', G: '#3dd6c6',
  S: '#c9d3e6', T: '#8a96ab', U: '#e7ecf5', c: '#33405a', s: '#3dd6c6'};
const CREATURE_OPACITY = {g: 0.55, G: 0.25};
const CREATURE_TINTS = {sick: ['#a3b86c', 0.5], asleep: ['#0a0d14', 0.25]};
const CREATURE_UNTINTED = 'ewzq';
const creature = {key: '', groups: [], frame: 0, seenWake: undefined};
let creatureTimer = null;

/* ---------- growth: the whole curve is growthThreshold ---------- */

function growthThreshold(step) {
  return GROWTH_FIRST_NEED * (Math.pow(GROWTH_RATIO, step - 1) - 1) / (GROWTH_RATIO - 1);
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

function creatureFeatures(cells, art, pose, phase, index) {
  const at = ([x, y]) => [x + pose.dx, y + pose.dy];
  if (phase >= 2) creatureStamp(cells, art.crest.frames[index % art.crest.frames.length], ...at(art.crest.at));
  if (phase >= 3) creatureDots(cells, art.marks, pose.dx, pose.dy);
}

function creatureBody(art, turn, phase, index) {
  const pose = art.poses[turn.pose];
  const cells = creatureCells();
  creatureStamp(cells, pose.rows, 0, 0);
  creatureFeatures(cells, art, pose, phase, index);
  creatureFace(cells, art, pose, turn);
  if (phase >= 5) creatureDots(cells, art.gem, pose.dx, pose.dy);
  if (phase >= 7) creatureStamp(cells, art.crown.rows, art.crown.at[0] + pose.dx, art.crown.at[1] + pose.dy);
  return cells;
}

function creatureEgg(index, cracked) {
  const egg = CREATURE_KIT.egg[index % CREATURE_KIT.egg.length];
  const cells = creatureCells();
  creatureStamp(cells, egg.rows, 0, 0);
  if (cracked) creatureDots(cells, CREATURE_KIT.crack, egg.dx, egg.dy);
  return cells;
}

function creatureGlow(cells, index) {
  const solid = cells.map(row => row.map(cell => cell !== '.'));
  const lit = (x, y) => Boolean(solid[y] && solid[y][x]);
  cells.forEach((row, y) => row.forEach((cell, x) => {
    if (!solid[y][x] && (lit(x - 1, y) || lit(x + 1, y) || lit(x, y - 1) || lit(x, y + 1))) row[x] = index % 2 ? 'G' : 'g';
  }));
}

function creatureExtras(cells, turn, index, phase) {
  if (phase >= 6) {
    const orbit = CREATURE_KIT.orbit;
    [0, 2].forEach(shift => creatureStamp(cells, ['q'], ...orbit[(index + shift) % orbit.length]));
  }
  if (!turn.extra) return;
  const frames = CREATURE_KIT.extras[turn.extra];
  frames[index % frames.length].forEach(patch => creatureStamp(cells, patch.rows, ...patch.at));
}

function creatureCompose(species, mood, index, phase, step) {
  const art = CREATURE_ART[species];
  const turn = creatureTurn(mood, index);
  const cracked = step >= CREATURE_PHASES[1].from - 1;
  const cells = phase === 0 ? creatureEgg(index, cracked) : creatureBody(art, turn, phase, index);
  if (phase >= 4) creatureGlow(cells, index);
  creatureExtras(cells, turn, index, phase);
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

function creaturePalette(species, mood) {
  const palette = Object.assign({}, CREATURE_COLOURS, CREATURE_ART[species].palette);
  const tint = CREATURE_TINTS[mood];
  if (!tint) return palette;
  for (const [cell, colour] of Object.entries(palette)) {
    if (!CREATURE_UNTINTED.includes(cell)) palette[cell] = mixColour(colour, tint[0], tint[1]);
  }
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
  const palette = creaturePalette(view.species, view.mood);
  const loop = CREATURE_KIT.loops[view.mood];
  creature.groups = loop.map((turn, index) => creatureGroup(creatureScene(view.species, view.mood, index, view.step), palette));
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

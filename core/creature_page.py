"""The creature card on the Home page (P-46, P-47, P-48): its markup, its style and its script.

The card is the first thing in Home's grid. The script draws the creature on a canvas of CREATURE_PIXELS logical
pixels with the procedural sprite engine (core.creature_sprite, core.creature_species, core.creature_motion), scaled
up by a whole number of device pixels so it stays crisp. Every frame of the loop being shown is pre-rendered once into
an offscreen canvas when the creature's form, activity or look changes; the one timer (CREATURE_FPS frames a second)
only blits. The timer stops while the tab is hidden and never starts for a visitor who asked for less motion, who sees
frame 0 and no moments.

Growth: CREATURE_STEPS steps over a curve solved once at load (growthThreshold, the last step at GROWTH_LAST_NEED),
the fifteen phases and the seven body forms come from core.creature_art. What the creature does comes from the status
Home already polls (creatureActivity): the model server, a pause, the news of the newest journal row, the live state,
and in a wake its urge, its tool (CREATURE_DOING) and its lanes. A long idle or sleep rotates through the loops of its
family every 30 to 60 s. Moments, each for one poll: a phase or form change plays the evolution, every 1,000 wakes
the fireworks, one poll in 200 the rare golden shimmer. Text from the server (the name) reaches the page through
textContent only.
"""

from __future__ import annotations

import json

from core.creature_art import page_data
from core.creature_motion import MOTION_SCRIPT
from core.creature_species import SPECIES_SCRIPT
from core.creature_sprite import SPRITE_SCRIPT

CREATURE_CARD = (
    '<div class="card creature span-all" id="creature-card" role="img" aria-label="Your creature is on its way">'
    '<div class="creature-stage"><canvas id="creature-sprite" class="creature-sprite" width="64" height="64" aria-hidden="true"></canvas></div>'
    '<div class="creature-info"><div class="creature-title"><span id="creature-name" class="creature-name"></span>'
    '<span id="creature-species" class="chip info" hidden></span><span id="creature-pause" class="badge" hidden>Paused</span></div>'
    '<p id="creature-line" class="creature-line">Waiting for the creature</p>'
    '<div class="creature-growth"><span id="creature-step" class="mono"></span><span id="creature-phase" class="chip live" hidden></span>'
    '<span id="creature-lineage" class="caption"></span></div>'
    '<div class="meter thin" aria-hidden="true"><span id="creature-bar-fill"></span></div>'
    '<p id="creature-next" class="caption"></p></div></div>\n'
)

CREATURE_STYLE = r"""<style>
.creature{flex-direction:row;align-items:center;gap:20px}
.creature-stage{flex:none;display:flex;align-items:center;justify-content:center;width:208px;height:208px;padding:4px;
  border-radius:var(--radius-small);border:1px solid var(--hairline);
  background:radial-gradient(84px 10px at 50% 92%,rgba(0,0,0,.45),transparent 72%),rgba(255,255,255,.015)}
.creature-sprite{display:block;width:112px;height:112px;image-rendering:pixelated;image-rendering:crisp-edges}
.creature-info{display:flex;flex-direction:column;gap:6px;min-width:0;flex:1}
.creature-title{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.creature-name{font:650 22px/1.2 var(--sans);letter-spacing:-.01em;overflow-wrap:anywhere}
.creature-line{font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.creature-growth{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13px}
.creature .meter{max-width:360px}
#creature-bar-fill{width:0;--tone:var(--violet)}
@media (max-width:640px){
  .creature{flex-direction:column;align-items:stretch;gap:8px}
  .creature-stage{width:100%;height:150px}
  .creature-sprite{max-width:140px;max-height:140px}
}
</style>"""

PAGE_SCRIPT = r"""
const CREATURE_ACTIVITIES = CREATURE_DATA.activities;
const CREATURE_DOING = CREATURE_DATA.doing;
const CREATURE_LINEAGES = CREATURE_DATA.lineages;
const CREATURE_PHASES = CREATURE_DATA.phases;
const CREATURE_FORMS = CREATURE_DATA.forms;
const CREATURE_URGE_FIRST = new Set(CREATURE_DATA.urgeFirst);
const CREATURE_FAMILIES = [CREATURE_DATA.idleLoops, CREATURE_DATA.dreamLoops];  // the loops a long idle or sleep rotates through
const CREATURE_FPS = 9;
const CREATURE_STEPS = CREATURE_DATA.growth.steps;
const GROWTH_FIRST_NEED = CREATURE_DATA.growth.first_need;  // progress that lifts the creature from step 1 to step 2
const GROWTH_LAST_NEED = CREATURE_DATA.growth.last_need;  // progress that lifts it to the last step
const GROWTH_RATIO = growthSolveRatio();  // each step needs this much more than the one before (about 1.1159 for 80 steps)
const CREATURE_SIZE_MIN = 112;
const CREATURE_SIZE_MAX = 192;
const CREATURE_ASLEEP_STATES = new Set(['sleeping', 'resting']);
const CREATURE_WAITING_STATE = 'waiting for the model node';  // core.node_watch.WAITING_FOR_NODE
const CREATURE_ROTATE_S = [30, 60];
const CREATURE_RARE_CHANCE = 1 / 200;
const CREATURE_ANNIVERSARY = 1000;
const creature = {key: '', frames: [], intro: [], introAt: 0, frame: 0, memory: {}, base: '', variant: 'idle', ticks: 0, rotateAt: 0,
  rare: false, dreams: [], view: null};
let creatureTimer = null;

/* ---------- growth: the whole curve is growthThreshold ---------- */

function growthCurve(step, ratio) {
  return GROWTH_FIRST_NEED * (Math.pow(ratio, step - 1) - 1) / (ratio - 1);
}

/* the need of the last step only grows with the ratio, so halve the range until it meets GROWTH_LAST_NEED; low never
   passes it, so the last step is reached at that wake and not one later (core.creature.growth_need solves it the same) */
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

function creatureFormIndex(name) {
  return CREATURE_FORMS.findIndex(form => form.name === name);
}

function creatureForm(step) {
  let found = -1;
  CREATURE_FORMS.forEach((form, index) => { if (step >= form.from) found = index; });
  return {index: found, name: found < 0 ? 'egg' : CREATURE_FORMS[found].name};
}

/* ---------- what it is doing ---------- */

function creatureDoing(name) {
  return typeof name === 'string' && Object.prototype.hasOwnProperty.call(CREATURE_DOING, name) ? CREATURE_DOING[name] : 'thinking';
}

function creaturePaused(status) {
  return Boolean(status.paused) || String((status.live || {}).state || '').startsWith('paused');
}

function creatureNews(status, seenWake) {
  const last = (status.journal || [])[0];
  return last && isNumber(last.wake) && isNumber(seenWake) && last.wake > seenWake ? last : null;
}

function creatureNewsActivity(row) {
  if (String(row.ended || '').includes('time ran out')) return 'timeout';
  if (row.verdict === 'KEPT') return 'happy';
  return row.verdict === 'REVERTED' || row.verdict === 'FAILED' ? 'sad' : null;
}

/* finish called at the last poll and the same wake now using another tool: the finish gate refused it, a check failed */
function creatureWorking(status, live, memory) {
  const tool = String(live.tool || '');
  const urge = String(live.urge || '');
  if (memory.lastTool === 'finish' && memory.lastWake === live.wake && tool && tool !== 'finish') return 'startled';
  if (CREATURE_URGE_FIRST.has(urge)) return creatureDoing(urge);
  if (creatureDoing(tool) !== 'thinking') return creatureDoing(tool);
  if ((status.lanes || []).length > 1) return 'lanes';
  return creatureDoing(urge);
}

function creatureActivity(status, memory) {
  if (isNumber((status.mind || {}).failing_since)) return 'sick';
  if (creaturePaused(status)) return 'idle';
  const news = creatureNews(status, memory.seenWake);
  const told = news ? creatureNewsActivity(news) : null;
  if (told) return told;
  const live = status.live || {};
  const state = String(live.state || '');
  if (state === CREATURE_WAITING_STATE) return 'waiting';
  if (state === 'waking') return creatureWorking(status, live, memory);
  return CREATURE_ASLEEP_STATES.has(state) ? 'asleep' : 'idle';
}

function creatureDreams(status) {
  const done = (status.journal || []).map(row => creatureDoing(row && row.urge)).filter(activity => activity !== 'thinking');
  return [...new Set(done)].slice(0, 2);
}

/* ---------- moments: each for the one poll it happens in ---------- */

function creatureMoment(step, progress, memory) {
  const before = memory.seenStep;
  if (!isNumber(before) || step < before) return '';
  if (growthPhase(before).index !== growthPhase(step).index || creatureForm(before).index !== creatureForm(step).index) return 'evolved';
  const thousands = value => Math.floor(value / CREATURE_ANNIVERSARY);
  return isNumber(memory.seenProgress) && thousands(progress) > thousands(memory.seenProgress) ? 'anniversary' : '';
}

function creatureRoll() {
  return Math.random() < CREATURE_RARE_CHANCE;
}

function creatureView(status, memory) {
  const panel = status.creature;
  const progress = isNumber(panel.progress) ? panel.progress : 0;
  const step = growthStep(progress);
  const live = status.live || {};
  const news = creatureNews(status, memory.seenWake);
  return {
    species: panel.species, name: String(panel.name), born: panel.born, progress, step, phase: growthPhase(step).name,
    form: creatureForm(step).name, lineage: CREATURE_LINEAGES[panel.lineage] ? panel.lineage : null,
    activity: creatureActivity(status, memory), paused: creaturePaused(status), wake: isNumber(live.wake) && live.wake > 0 ? live.wake : 0,
    news: news ? news.wake : 0, moment: creatureMoment(step, progress, memory), before: isNumber(memory.seenStep) ? memory.seenStep : step,
    rare: creatureRoll(), dreams: creatureDreams(status),
  };
}

function creatureRemember(status, view) {
  const memory = creature.memory;
  const last = (status.journal || [])[0];
  const live = status.live || {};
  memory.seenWake = Math.max(memory.seenWake || 0, last && isNumber(last.wake) ? last.wake : 0);
  Object.assign(memory, {lastTool: String(live.tool || ''), lastWake: live.wake, seenStep: view.step, seenProgress: view.progress});
}

/* ---------- the words ---------- */

function creatureThousands(count) {
  return String(count).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function creatureArticle(word) {
  return (/^[aeiou]/i.test(word) ? 'an ' : 'a ') + word;
}

function creatureEvolvedInto(view) {
  if (growthPhase(view.before).index === growthPhase(view.step).index) return 'its ' + view.form + ' form';
  return creatureArticle((view.lineage ? CREATURE_LINEAGES[view.lineage].label + ' ' : '') + view.phase);
}

function creatureLine(view) {
  if (view.moment === 'evolved') return view.name + ' evolved into ' + creatureEvolvedInto(view) + '!';
  if (view.moment === 'anniversary') return view.name + ' celebrates ' + creatureThousands(Math.floor(view.progress / CREATURE_ANNIVERSARY) * CREATURE_ANNIVERSARY) + ' wakes!';
  const wake = view.wake ? ' (wake ' + view.wake + ')' : '';
  const special = {
    sick: ' is sick: the model server does not answer' + wake, happy: ' is happy: wake ' + view.news + ' kept a change',
    sad: ' is sad: wake ' + view.news + ' was reverted', timeout: ' ran out of time in wake ' + view.news,
    startled: ' is startled: a check failed, so it keeps working' + wake, idle: view.wake ? ' is idle' + wake : ' is waiting for its first wake',
  };
  const text = view.name + (special[view.activity] || ' is ' + CREATURE_ACTIVITIES[view.activity] + wake);
  return view.rare ? text + '. It shimmers golden for a moment' : text;
}

function creatureLineageWords(view) {
  return 'lineage: ' + (view.lineage ? CREATURE_LINEAGES[view.lineage].label : 'not decided yet');
}

function creatureLabel(view, speciesLabel) {
  const paused = view.paused ? ', paused' : '';
  return view.name + ', a ' + view.phase + ' ' + speciesLabel + ' in its ' + view.form + ' form, ' + creatureLineageWords(view) + ', is ' +
    CREATURE_ACTIVITIES[view.activity] + paused + '. Step ' + view.step + ' of ' + CREATURE_STEPS + '.';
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
  byId('creature-lineage').textContent = creatureLineageWords(view);
  byId('creature-next').textContent = creatureNextLine(view);
  byId('creature-bar-fill').style.width = (growthBar(view.progress, view.step) * 100).toFixed(1) + '%';
  byId('creature-card').setAttribute('aria-label', creatureLabel(view, speciesLabel));
}

/* ---------- pre-rendering, and the one timer that only blits ---------- */

function creatureCalm() {
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function creatureCanvas(image) {
  const canvas = document.createElement('canvas');
  canvas.width = image.width;
  canvas.height = image.height;
  const context = canvas.getContext('2d');
  const target = context.createImageData(image.width, image.height);
  target.data.set(image.data);
  context.putImageData(target, 0, 0);
  return canvas;
}

function creatureFit(step) {
  const sprite = byId('creature-sprite');
  const size = growthSize(step);
  const scale = Math.max(1, Math.round(size * (window.devicePixelRatio || 1) / CREATURE_PIXELS));
  sprite.width = CREATURE_PIXELS * scale;
  sprite.height = CREATURE_PIXELS * scale;
  sprite.style.width = size + 'px';
  sprite.style.height = size + 'px';
}

function creatureShow(canvas) {
  const sprite = byId('creature-sprite');
  const context = sprite.getContext('2d');
  context.imageSmoothingEnabled = false;
  context.clearRect(0, 0, sprite.width, sprite.height);
  if (canvas) context.drawImage(canvas, 0, 0, sprite.width, sprite.height);
}

function creatureSpec(view, activity) {
  return {species: view.species, step: view.step, lineage: view.lineage, activity, rare: view.rare, dreams: view.dreams};
}

function creatureIntro(view) {
  if (!view.moment || creatureCalm()) return [];
  if (view.moment === 'anniversary') return creatureLoop(Object.assign(creatureSpec(view, creature.variant), {overlay: 'fireworks'})).map(creatureCanvas);
  const before = creatureRender({species: view.species, step: view.before, lineage: view.lineage, activity: 'idle', frame: 0});
  const after = creatureRender(Object.assign(creatureSpec(view, 'idle'), {frame: 0}));
  return creatureEvolution(before, after).map(creatureCanvas);
}

function creatureRestartRotation() {
  creature.ticks = 0;
  creature.rotateAt = Math.round(CREATURE_FPS * (CREATURE_ROTATE_S[0] + Math.random() * (CREATURE_ROTATE_S[1] - CREATURE_ROTATE_S[0])));
}

function creatureFrames() {
  creature.frames = creatureLoop(creatureSpec(creature.view, creature.variant)).map(creatureCanvas);
  creature.frame = 0;
}

function creatureSprite(view) {
  if (view.activity !== creature.base) {
    creature.base = view.activity;
    creature.variant = view.activity;
    creatureRestartRotation();
  }
  Object.assign(creature, {view, rare: view.rare, dreams: view.dreams});
  creatureFit(view.step);
  creatureFrames();
  creature.intro = creatureIntro(view);
  creature.introAt = 0;
  creatureShow(creature.intro.length ? creature.intro[0] : creature.frames[0]);
}

function creatureRotate() {
  const family = CREATURE_FAMILIES.find(loops => loops[0] === creature.base);
  if (!family || ++creature.ticks < creature.rotateAt) return false;
  creature.variant = family[(family.indexOf(creature.variant) + 1) % family.length];
  creatureRestartRotation();
  creatureFrames();
  creatureShow(creature.frames[0]);
  return true;
}

function creatureTick() {
  if (creature.intro.length) {
    creature.introAt++;
    if (creature.introAt < creature.intro.length) return creatureShow(creature.intro[creature.introAt]);
    creature.intro = [];
    creature.frame = 0;
    return creatureShow(creature.frames[0]);
  }
  if (creatureRotate() || creature.frames.length < 2) return undefined;
  creature.frame = (creature.frame + 1) % creature.frames.length;
  return creatureShow(creature.frames[creature.frame]);
}

function creatureSyncTimer() {
  const calm = creatureCalm();
  if (calm && creature.frames.length) {
    creature.frame = 0;
    creatureShow(creature.frames[0]);
  }
  const wanted = creature.frames.length > 1 && !document.hidden && !calm;
  if (wanted && creatureTimer === null) creatureTimer = setInterval(creatureTick, Math.round(1000 / CREATURE_FPS));
  if (!wanted && creatureTimer !== null) {
    clearInterval(creatureTimer);
    creatureTimer = null;
  }
}

document.addEventListener('visibilitychange', creatureSyncTimer);

/* ---------- the card ---------- */

function creatureNote(text) {
  Object.assign(creature, {key: '', frames: [], intro: [], frame: 0, base: '', view: null});
  creatureShow(null);
  for (const id of ['creature-species', 'creature-pause', 'creature-phase']) byId(id).hidden = true;
  for (const id of ['creature-name', 'creature-step', 'creature-next', 'creature-lineage']) byId(id).textContent = '';
  byId('creature-line').textContent = text;
  byId('creature-card').setAttribute('aria-label', text);
  creatureSyncTimer();
}

function creatureDraw(status) {
  const panel = status.creature;
  if (!panel) return creatureNote('Waiting for the creature');
  if (panel.error) return creatureNote('The creature could not be read: ' + panel.error);
  if (!CREATURE_DATA.species[panel.species]) return creatureNote('The creature is a species this page does not know: ' + panel.species);
  const view = creatureView(status, creature.memory);
  creatureRemember(status, view);
  const key = Object.values(view).join('|');
  if (key !== creature.key) {
    creature.key = key;
    creatureTexts(view, CREATURE_DATA.species[view.species].label);
    creatureSprite(view);
  }
  return creatureSyncTimer();
}

function renderCreature(status) {
  try {
    creatureDraw(status);
  } catch (error) {
    creatureNote('The creature could not be drawn: ' + error.message);
  }
}
"""

CREATURE_SCRIPT = (
    "<script>\n'use strict';\nconst CREATURE_DATA = " + json.dumps(page_data(), separators=(",", ":")) + ";\n"
    + PAGE_SCRIPT + SPRITE_SCRIPT + SPECIES_SCRIPT + MOTION_SCRIPT + "</script>"
)

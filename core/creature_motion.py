"""The creature's activity loops and moments (P-48): part of the Home script, as text.

Every activity is a pose (CREATURE_POSES: how the body, eyes, mouth and hands move over the CREATURE_LOOP_FRAMES frames
of its loop) and a prop (CREATURE_PROPS: the little thing beside it, drawn from the anchors the species gave). The idle
hobby is a prop of each species' own (CREATURE_HOBBIES); a dream shows a small picture (CREATURE_DREAM_ICONS) of
something the creature did lately. creatureRender draws one frame of a spec (species, step, lineage, activity, frame,
and bare for the body alone, rare for the rare shimmer, overlay for the anniversary fireworks); creatureLoop draws all
of them. creatureEvolution turns the old form into the new one: a flash, a dithered dissolve and a burst.
"""

from __future__ import annotations

MOTION_SCRIPT = r"""
/* ---------- poses: one function a frame for each activity ---------- */
const CREATURE_LOOP_FRAMES = 8;
const CREATURE_FIREWORK_FRAMES = 16;
const CREATURE_POSE = {dx: 0, dy: 0, squash: 1, look: 0, up: 0, eyes: 'open', mouth: 'smile', armL: 0, armR: 0};
const CREATURE_HOP = [0, -3, -6, -8, -8, -6, -3, 0];
const CREATURE_TINTS = {sick: ['#a3b86c', 0.45], asleep: ['#0a0d14', 0.28], dream: ['#0a0d14', 0.28], dream2: ['#0a0d14', 0.28], sad: ['#5b7cff', 0.16]};
const CREATURE_IRIS = ['#ff9ad5', '#8ff0e4', '#b48cff', '#f5d76e'];  // the eternal's body colour, per frame
const CREATURE_CONFETTI = [CREATURE_INK.red, CREATURE_INK.gold, CREATURE_INK.teal, CREATURE_INK.pink, CREATURE_INK.blue, CREATURE_INK.leaf];

function poseAsleep(frame) {
  return {eyes: 'closed', mouth: frame % 4 < 2 ? 'flat' : 'o', squash: 1 + spriteWave(frame, 0) * 0.05};
}

const CREATURE_POSES = {
  idle: frame => ({dy: frame === 2 || frame === 3 ? -1 : 0, eyes: frame === 6 ? 'closed' : 'open', squash: 1 + spriteWave(frame, 0) * 0.03}),
  stretch: frame => ({squash: 1 + Math.max(0, spriteWave(frame, 0)) * 0.12, armL: 1 + spriteWave(frame, 0), armR: 1 + spriteWave(frame, 0), eyes: spriteWave(frame, 0) > 0.3 ? 'closed' : 'open', mouth: 'o'}),
  yawn: frame => ({eyes: 'sleepy', mouth: frame >= 2 && frame <= 5 ? 'open' : 'flat', armR: frame >= 2 && frame <= 5 ? 1.6 : 0.4, squash: frame >= 2 && frame <= 5 ? 1.05 : 1}),
  lookaround: frame => ({look: [-1, -1, -0.5, 0, 0.5, 1, 1, 0][frame], mouth: 'flat', dx: frame === 3 || frame === 7 ? 0 : (frame < 3 ? -1 : 1)}),
  hobby: frame => ({armL: 1, armR: 1, up: 0.5, eyes: frame === 5 ? 'happy' : 'open', dy: frame % 4 === 1 ? -1 : 0}),
  thinking: frame => ({up: -1, look: 0.6, armR: 1.4, mouth: 'flat', dy: frame % 4 === 0 ? 0 : -0.5 * (frame % 2)}),
  asleep: poseAsleep, dream: poseAsleep, dream2: poseAsleep,
  sick: frame => ({dx: frame % 2 ? 1 : 0, eyes: 'sleepy', mouth: 'wavy', squash: 0.97}),
  happy: frame => ({dy: CREATURE_HOP[frame], eyes: 'happy', mouth: 'grin', armL: 2, armR: 2}),
  sad: frame => ({squash: 0.94, eyes: 'sad', mouth: 'frown', up: 0.6, look: frame < 4 ? -0.3 : 0.3}),
  startled: frame => ({dy: [0, -4, -3, -1, 0, 0, -1, 0][frame], eyes: 'wide', mouth: 'o', armL: 2, armR: 2, dx: frame % 2 && frame < 4 ? 1 : 0}),
  timeout: frame => ({eyes: 'sleepy', mouth: frame % 4 < 2 ? 'flat' : 'wavy', look: 0.8, up: -0.3, squash: 0.97}),
  writing: frame => ({armL: frame % 2 ? 1 : 0.75, armR: frame % 2 ? 0.75 : 1, up: 0.8, mouth: frame === 4 ? 'o' : 'smile'}),
  reading: frame => ({armL: 1, armR: 1, up: 0.6, look: spriteWave(frame, 0), mouth: 'flat'}),
  running: frame => ({look: 1, up: 0.2, armR: frame % 4 < 2 ? 1.25 : 1.05, mouth: frame === 7 ? 'grin' : 'smile'}),
  searching: frame => ({armR: 1.3, look: spriteWave(frame, 0), up: 0.3, mouth: 'flat'}),
  exam: frame => ({up: 0.8, armR: 1, armL: 0.6, mouth: 'flat', dx: frame % 4 === 3 ? 1 : 0}),
  lanes: frame => ({look: frame < 4 ? -1 : 1, armL: frame % 4 < 2 ? 2 : 1, armR: frame % 4 < 2 ? 1 : 2, eyes: frame === 3 ? 'happy' : 'open'}),
  blueprint: frame => ({armL: 2, armR: 2, dx: [-1, 0, 1, 0, -1, 0, 1, 0][frame], dy: frame % 2 ? -1 : 0, up: -0.6}),
  talking: frame => ({mouth: frame % 2 ? 'open' : 'smile', look: 0.6, up: -0.4, armR: frame < 4 ? 1.5 : 1.1}),
  pruning: frame => ({armL: 1, armR: 1, up: 0.8, dx: Math.round(spriteWave(frame, 0)), mouth: 'flat'}),
  repair: frame => ({armR: frame % 2 ? 1.7 : 1, up: 0.4, look: 0.8, eyes: frame % 4 === 1 ? 'wide' : 'open', mouth: 'flat'}),
  exploring: frame => ({armL: 1, armR: 1.1, look: spriteWave(frame, 0), dy: frame % 2 ? -1 : 0, dx: frame < 4 ? 0 : 1}),
  play: frame => ({armL: frame % 4 < 2 ? 2 : 1.2, armR: frame % 4 < 2 ? 1.2 : 2, eyes: frame === 2 ? 'happy' : 'open', up: -0.8, mouth: 'grin'}),
  compacting: frame => ({armL: 1, armR: 1, up: 0.7, mouth: frame > 5 ? 'grin' : 'flat'}),
  downloading: frame => ({up: frame < 5 ? -1 : 0.3, armL: frame < 5 ? 2 : 1, armR: frame < 5 ? 2 : 1, eyes: frame >= 6 ? 'happy' : 'open', mouth: frame >= 6 ? 'grin' : 'o'}),
  waiting: frame => ({look: Math.cos(frame / 8 * Math.PI * 2), up: Math.sin(frame / 8 * Math.PI * 2) - 0.4, mouth: 'flat', squash: 1 + spriteWave(frame, 0) * 0.02}),
  committing: frame => ({armR: [2, 1.8, 1.4, 1, 1, 1.2, 1.6, 2][frame], up: 0.6, look: 0.6, eyes: frame === 3 ? 'happy' : 'open'}),
};

/* ---------- props: each draws into the prop layer from the anchors ---------- */

function propGlyphs(layer, x, y, frame) {
  const glyphs = [['k.', '.k', 'k.'], ['.k', 'k.', '.k'], ['kk', '.k', 'kk'], ['k', '.', 'k']];
  [CREATURE_INK.teal, CREATURE_INK.gold, CREATURE_INK.pink].forEach((colour, at) => {
    const rise = (frame * 2 + at * 6) % 16;
    spriteGlyph(layer, glyphs[(at + frame) % glyphs.length], x - 8 + at * 7, y - 6 - rise, {k: [colour, 0]});
  });
}

function propKeyboard(layer, A, frame) {
  const y = A.ground - 4;
  spritePoly(layer, [[A.cx - 10, y + 4], [A.cx - 8, y], [A.cx + 8, y], [A.cx + 10, y + 4]], CREATURE_INK.dark);
  for (let key = 0; key < 6; key++) spritePut(layer, A.cx - 7 + key * 3, y + 1.5, spriteRamp(CREATURE_INK.metal), (key + frame) % 3 ? 0 : 2);
  propGlyphs(layer, A.cx, y, frame);
}

function propBook(layer, x, y, frame) {
  spritePoly(layer, [[x - 7, y], [x, y + 2], [x + 7, y], [x + 7, y + 6], [x, y + 8], [x - 7, y + 6]], CREATURE_INK.paper);
  spriteLine(layer, x, y + 2, x, y + 8, CREATURE_INK.wood, 2);
  [1, 3].forEach(row => { spriteLine(layer, x - 5, y + row + 1, x - 2, y + row + 1.6, CREATURE_INK.cloud, 2); spriteLine(layer, x + 2, y + row + 1.6, x + 5, y + row + 1, CREATURE_INK.cloud, 2); });
  if (frame === 4 || frame === 5) spriteLine(layer, x, y + 2, x + (frame === 4 ? 4 : -4), y - 1, CREATURE_INK.paper, 0);
}

function propGear(layer, x, y, frame) {
  spriteEllipse(layer, x, y, 3.2, 3.2, CREATURE_INK.metal);
  for (let tooth = 0; tooth < 6; tooth++) {
    const angle = tooth / 6 * Math.PI * 2 + frame * Math.PI / 12;
    spriteRect(layer, x + Math.cos(angle) * 4 - 0.8, y + Math.sin(angle) * 4 - 0.8, 1.6, 1.6, CREATURE_INK.metal);
  }
  spriteEllipse(layer, x, y, 1.2, 1.2, CREATURE_INK.dark, 1);
}

function propMachine(layer, A, frame) {
  const [x, y] = [50, A.ground - 13];
  spriteRect(layer, x, y, 11, 13, CREATURE_INK.metal);
  spriteRect(layer, x + 2, y + 2, 7, 4, CREATURE_INK.dark, 1);
  spriteRect(layer, x + 2, y + 8, 7, 2, CREATURE_INK.dark, 1);
  spriteRect(layer, x + 2, y + 8, Math.max(0.9, (frame + 1) / 8 * 7), 2, CREATURE_INK.leaf, 0);
  spritePut(layer, x + 3 + (frame % 4), y + 3.5, spriteRamp(CREATURE_INK.leaf), 0);
  propGear(layer, x + 5, y - 4, frame);
}

function propGlobe(layer, x, y, frame) {
  spriteEllipse(layer, x, y, 5, 5, CREATURE_INK.blue);
  [[-2, -2], [1, 1], [3, -3], [-3, 2]].forEach(([dx, dy]) => {
    const across = ((dx + frame + 5) % 10) - 5;
    if (Math.abs(across) < 4) spriteEllipse(layer, x + across, y + dy, 1.4, 1, CREATURE_INK.leaf, 1);
  });
  spriteLine(layer, x, y + 5, x, y + 7, CREATURE_INK.wood, 2);
  spriteLine(layer, x - 3, y + 8, x + 3, y + 8, CREATURE_INK.wood, 2);
}

function propMagnifier(layer, A, frame) {
  const [hx, hy] = A.right;
  const x = hx - 2 + spriteWave(frame, 0) * 3;
  spriteLine(layer, hx + 1, hy + 2, x, hy - 3, CREATURE_INK.wood, 2);
  spriteEllipse(layer, x, hy - 6, 4, 4, CREATURE_INK.metal, 1);
  spriteEllipse(layer, x, hy - 6, 2.8, 2.8, CREATURE_INK.glass, 0);
  spritePut(layer, x - 1, hy - 7, spriteRamp(CREATURE_INK.white), 0);
  propGlobe(layer, 8, A.ground - 9, frame);
}

function propExam(layer, A, frame) {
  const [x, y] = [A.cx - 6, A.ground - 7];
  spriteRect(layer, x, y, 12, 7, CREATURE_INK.paper);
  for (let row = 0; row < 3; row++) spriteLine(layer, x + 2, y + 1.5 + row * 2, x + 2 + Math.min(8, (frame + row * 3) % 9), y + 1.5 + row * 2, CREATURE_INK.blue, 2);
  const tip = [x + 2 + (frame % 8), y + 1.5 + (frame % 3) * 2];
  spriteLine(layer, tip[0], tip[1], tip[0] + 4, tip[1] - 6, CREATURE_INK.gold, 1);
  spritePut(layer, tip[0], tip[1], spriteRamp(CREATURE_INK.dark), 1);
  const face = A.face || {x: A.cx, y: A.cy, gap: 4, size: 2};
  spriteEllipse(layer, face.x + face.gap + face.size + 3, face.y - 1 + (frame % 4), 1.2, 1.8, CREATURE_INK.glass, 0);
}

function propLanes(layer, A, frame, scene) {
  const places = [[7, CREATURE_GROUND], [57, CREATURE_GROUND], [9, 26]];
  const shown = frame < 2 ? 1 : frame < 4 ? 2 : 3;
  places.slice(0, shown).forEach(([x, ground], at) => {
    const mini = creatureScene(Object.assign({}, scene.spec, {step: CREATURE_FORMS[0].from, lineage: null, frame: (frame + at * 2) % 8, activity: 'writing'}));
    spriteOver(layer, creatureBodyLayer(mini, x, ground - (frame + at) % 2, 0.5).layer);
  });
}

function propBlueprint(layer, A) {
  const [left, right] = [A.left, A.right];
  const y = Math.min(left[1], right[1]) - 4;
  spriteRect(layer, left[0] - 1, y, right[0] - left[0] + 2, 5, CREATURE_INK.blue);
  for (let x = left[0] + 2; x < right[0]; x += 3) spriteLine(layer, x, y + 1, x, y + 4, CREATURE_INK.white, 0);
  spriteLine(layer, left[0] + 1, y + 2.5, right[0] - 1, y + 2.5, CREATURE_INK.white, 0);
  [left, right].forEach(([x]) => spriteEllipse(layer, x, y + 2.5, 1.6, 3, CREATURE_INK.paper));
}

function propBubble(layer, x, y, rx, ry, towards) {
  spritePoly(layer, [[x - 2, y + ry - 1], [towards[0], towards[1]], [x + 2, y + ry - 1]], CREATURE_INK.white);
  spriteEllipse(layer, x, y, rx, ry, CREATURE_INK.white);
}

function propSpeech(layer, A, frame) {
  const face = A.face || {x: A.cx, y: A.cy};
  propBubble(layer, 48, 11, 10, 6, [face.x + 6, face.y - 2]);
  for (let dot = 0; dot < frame % 4; dot++) spriteEllipse(layer, 44 + dot * 4, 11, 1, 1, CREATURE_INK.eye, 1);
}

function propBroom(layer, A, frame) {
  const [hx, hy] = A.right;
  const sweep = spriteWave(frame, 0) * 4;
  const foot = [hx + 4 + sweep, A.ground];
  spriteLine(layer, hx, hy - 6, foot[0], foot[1] - 3, CREATURE_INK.wood, 1);
  spritePoly(layer, [[foot[0] - 2, foot[1] - 4], [foot[0] + 2, foot[1] - 4], [foot[0] + 4, foot[1]], [foot[0] - 4, foot[1]]], CREATURE_INK.gold);
  [0, 1, 2].forEach(at => spritePut(layer, foot[0] - sweep * 0.8 - 3 - at * 2, A.ground - 1 - ((frame + at) % 3), spriteRamp(CREATURE_INK.cloud), 1));
}

function propWrench(layer, A, frame) {
  const [hx, hy] = A.right;
  const angle = -0.9 + (frame % 2) * 0.9;
  const tip = [hx + Math.cos(angle) * 8, hy + Math.sin(angle) * 8];
  spriteLine(layer, hx, hy, tip[0], tip[1], CREATURE_INK.metal, 1);
  spriteEllipse(layer, tip[0], tip[1], 2.2, 2.2, CREATURE_INK.metal);
  spritePut(layer, tip[0] + 0.5, tip[1] - 0.5, spriteRamp(CREATURE_INK.dark), 1);
  if (frame % 2) [[2, -3], [4, 0], [1, 3], [-2, -2]].forEach(([dx, dy], at) => spritePut(layer, tip[0] + dx, tip[1] + dy, spriteRamp(at % 2 ? CREATURE_INK.white : CREATURE_INK.gold), 0));
}

function propMap(layer, A, frame) {
  const [lx, ly] = A.left;
  spriteRect(layer, lx - 5, ly - 4, 9, 7, CREATURE_INK.paper);
  [[-3, -2], [-1, -1], [1, 0]].forEach(([dx, dy], at) => { if (at <= frame % 4) spritePut(layer, lx + dx, ly + dy, spriteRamp(CREATURE_INK.red), 1); });
  spriteGlyph(layer, ['k.k', '.k.', 'k.k'], lx + 1, ly - 3, {k: [CREATURE_INK.red, 1]});
  const [rx, ry] = A.right;
  spriteEllipse(layer, rx + 2, ry - 2, 3.5, 3.5, CREATURE_INK.gold);
  spriteEllipse(layer, rx + 2, ry - 2, 2.4, 2.4, CREATURE_INK.paper, 0);
  const angle = frame * Math.PI / 4 + spriteWave(frame, 0) * 0.4;
  spriteLine(layer, rx + 2.5, ry - 1.5, rx + 2.5 + Math.cos(angle) * 2.2, ry - 1.5 + Math.sin(angle) * 2.2, CREATURE_INK.red, 1);
}

function propBall(layer, A, frame) {
  const height = Math.abs(spriteWave(frame, 0)) * 9;
  const x = A.cx + (frame % 4 < 2 ? -1 : 1) * A.rx * 0.4;
  const y = A.top[1] - 3 - height;
  spriteEllipse(layer, x, y, 3, 3, CREATURE_INK.red);
  spriteLine(layer, x - 2.5, y + (frame % 2), x + 2.5, y - (frame % 2), CREATURE_INK.white, 0);
}

function propScroll(layer, A, frame) {
  const width = 18 - frame * 1.6;
  const [x, y] = [A.cx - width / 2, Math.min(A.left[1], A.right[1]) - 1];
  spriteRect(layer, x, y, width, 6, CREATURE_INK.paper);
  for (let row = 0; row < 2; row++) spriteLine(layer, x + 2, y + 2 + row * 2, x + width - 2, y + 2 + row * 2, CREATURE_INK.cloud, 2);
  [x, x + width].forEach(end => spriteEllipse(layer, end, y + 3, 1.6, 3.6, CREATURE_INK.wood));
  if (frame >= 6) spriteGlyph(layer, ['.k.', 'kKk', '.k.'], A.cx - 1, y - 5, {k: [CREATURE_INK.gold, 1], K: [CREATURE_INK.white, 0]});
}

function propBox(layer, A, frame) {
  const landed = frame >= 6;
  const y = landed ? Math.min(A.left[1], A.right[1]) - 6 : 2 + frame * 5;
  spriteRect(layer, A.cx - 4, y, 8, 7, CREATURE_INK.wood);
  spriteLine(layer, A.cx, y, A.cx, y + 7, CREATURE_INK.gold, 0);
  if (!landed) spriteGlyph(layer, ['.k.', '.k.', 'kkk', '.k.'], A.cx + 7, y, {k: [CREATURE_INK.leaf, 0]});
}

function propOrb(layer, A, frame) {
  const [x, y] = [50, 14];
  spriteEllipse(layer, x, y, 5, 5, CREATURE_INK.violet);
  spriteEllipse(layer, x - 1.5, y - 1.5, 1.6, 1.6, CREATURE_INK.white, 0);
  spriteRing(layer, x, y, 8, 3, CREATURE_INK.gold, 1, 4, frame);
}

function propStamp(layer, A, frame) {
  const [x, y] = [A.cx + 2, A.ground - 4];
  spriteRect(layer, x - 6, y, 12, 4, CREATURE_INK.paper);
  if (frame >= 3) spriteEllipse(layer, x, y + 2, 2.4, 1.6, CREATURE_INK.red, frame === 3 ? 0 : 1);
  const lift = [8, 6, 3, 0, 0, 2, 5, 8][frame];
  spriteRect(layer, x - 3, y - 3 - lift, 6, 2.4, CREATURE_INK.red);
  spriteRect(layer, x - 1, y - 7 - lift, 2, 4, CREATURE_INK.wood);
  spriteEllipse(layer, x, y - 8 - lift, 2, 1.6, CREATURE_INK.wood);
}

function propAlarm(layer, A, frame) {
  const [x, y] = A.top;
  spriteGlyph(layer, ['k...k', '.k.k.', '..k..', '.k.k.', 'k...k'], Math.round(x) - 2, Math.round(y) - 9 - (frame % 2), {k: [CREATURE_INK.red, 1]});
  [-1, 1].forEach(side => spriteEllipse(layer, A.cx + side * (A.rx + 3), A.cy - A.ry * 0.4 + (frame % 4), 1.2, 1.8, CREATURE_INK.glass, 0));
}

function propHourglass(layer, A, frame) {
  const [x, y] = [53, A.ground - 16];
  spriteRect(layer, x - 4, y, 8, 1.6, CREATURE_INK.wood);
  spriteRect(layer, x - 4, y + 13, 8, 1.6, CREATURE_INK.wood);
  spritePoly(layer, [[x - 3, y + 1.5], [x + 3, y + 1.5], [x, y + 7.5]], CREATURE_INK.glass, 0);
  spritePoly(layer, [[x, y + 7.5], [x + 3, y + 13], [x - 3, y + 13]], CREATURE_INK.glass, 0);
  const left = 1 - frame / 8;
  spritePoly(layer, [[x - 3 * left, y + 7.5 - 5 * left], [x + 3 * left, y + 7.5 - 5 * left], [x, y + 7.5]], CREATURE_INK.gold, 1);
  spritePoly(layer, [[x - 3, y + 13], [x + 3, y + 13], [x, y + 13 - 5 * (1 - left) - 0.5]], CREATURE_INK.gold, 1);
  spritePut(layer, x, y + 8 + (frame % 3) * 1.5, spriteRamp(CREATURE_INK.gold), 0);
}

function propThermometer(layer, A, frame) {
  const face = A.face || {x: A.cx, mouth: A.cy};
  const [x, y] = [face.x + 2, face.mouth + 1];
  spriteLine(layer, x, y, x + 7, y - 3, CREATURE_INK.white, 0);
  spriteEllipse(layer, x + 8, y - 3.5, 1.4, 1.4, CREATURE_INK.red);
  spriteEllipse(layer, (face.x || A.cx) - 6, A.cy - A.ry * 0.5 + (frame % 4), 1, 1.6, CREATURE_INK.glass, 0);
}

function propSleep(layer, A, frame) {
  [0, 4].forEach(shift => {
    const rise = (frame + shift) % 8;
    spriteGlyph(layer, ['kkk', '.k.', 'kkk'], Math.round(A.top[0] + 6 + rise), Math.round(A.top[1] - 2 - rise * 1.5), {k: [CREATURE_INK.blue, 0]});
  });
}

function propConfetti(layer, frame) {
  for (let piece = 0; piece < 14; piece++) {
    const x = (piece * 37 + 5) % 60 + 2;
    const y = (piece * 13 + frame * 5) % 48;
    spriteRect(layer, x, y, piece % 3 ? 1 : 2, piece % 3 ? 2 : 1, CREATURE_CONFETTI[piece % CREATURE_CONFETTI.length], 1);
  }
}

function propRain(layer, A, frame) {
  const [x, y] = [A.top[0], Math.max(6, A.top[1] - 10)];
  [[-5, 0, 4], [0, -2, 5], [5, 0, 4]].forEach(([dx, dy, r]) => spriteEllipse(layer, x + dx, y + dy, r, r * 0.75, CREATURE_INK.cloud));
  for (let drop = 0; drop < 4; drop++) {
    const fall = (frame * 2 + drop * 3) % 8;
    spriteLine(layer, x - 6 + drop * 4, y + 4 + fall, x - 6 + drop * 4, y + 5 + fall, CREATURE_INK.rain, 0);
  }
}

function propThought(layer, A, frame) {
  [[4, -2, 1], [7, -6, 1.5], [11, -11, 2.2]].forEach(([dx, dy, r], at) => { if (at <= frame % 4) spriteEllipse(layer, A.top[0] + dx, A.top[1] + dy, r, r, CREATURE_INK.white); });
}

function propDream(layer, A, frame, scene, which) {
  [[5, -1, 1], [8, -5, 1.6]].forEach(([dx, dy, r]) => spriteEllipse(layer, A.top[0] + dx, A.top[1] + dy, r, r, CREATURE_INK.cloud));
  propBubble(layer, 50, 12, 10, 8, [A.top[0] + 8, A.top[1] - 5]);
  const dreams = scene.spec.dreams || [];
  const icon = CREATURE_DREAM_ICONS[dreams[which]] || CREATURE_DREAM_ICONS.thinking;
  icon(layer, 50, 12 + (frame % 4 < 2 ? 0 : -1), frame);
  propSleep(layer, {top: [A.top[0] - 14, A.top[1]]}, frame);
}

/* the dream pictures: small enough to fit a bubble */
const CREATURE_DREAM_ICONS = {
  writing: (layer, x, y, frame) => { spriteRect(layer, x - 5, y + 1, 10, 3, CREATURE_INK.dark); spriteGlyph(layer, ['k.k', '.k.'], x - 1, y - 4 + (frame % 2), {k: [CREATURE_INK.teal, 0]}); },
  reading: (layer, x, y, frame) => propBook(layer, x, y - 3, frame),
  exam: (layer, x, y) => { spriteRect(layer, x - 4, y - 4, 8, 8, CREATURE_INK.paper); spriteGlyph(layer, ['....k', '...k.', 'k.k..', '.k...'], x - 2, y - 2, {k: [CREATURE_INK.leaf, 1]}); },
  play: (layer, x, y, frame) => spriteEllipse(layer, x, y - (frame % 4 < 2 ? 0 : 2), 3, 3, CREATURE_INK.red),
  exploring: (layer, x, y, frame) => { spriteEllipse(layer, x, y, 4, 4, CREATURE_INK.gold); spriteLine(layer, x, y, x + Math.cos(frame) * 3, y + Math.sin(frame) * 3, CREATURE_INK.red, 1); },
  searching: (layer, x, y) => { spriteEllipse(layer, x - 1, y - 1, 3, 3, CREATURE_INK.glass, 0); spriteLine(layer, x + 1, y + 1, x + 4, y + 4, CREATURE_INK.wood, 1); },
  running: (layer, x, y, frame) => propGear(layer, x, y, frame),
  talking: (layer, x, y) => { spriteEllipse(layer, x, y, 5, 3, CREATURE_INK.paper); spriteGlyph(layer, ['k.k.k'], x - 2, y, {k: [CREATURE_INK.eye, 1]}); },
  repair: (layer, x, y) => { spriteLine(layer, x - 3, y + 3, x + 2, y - 2, CREATURE_INK.metal, 1); spriteEllipse(layer, x + 2.5, y - 2.5, 2, 2, CREATURE_INK.metal); },
  pruning: (layer, x, y) => { spriteLine(layer, x - 3, y - 4, x + 1, y + 1, CREATURE_INK.wood, 1); spritePoly(layer, [[x - 1, y], [x + 3, y], [x + 4, y + 4], [x - 2, y + 4]], CREATURE_INK.gold); },
  thinking: (layer, x, y) => spriteGlyph(layer, ['..k..', '.kKk.', 'kKKKk', '.kKk.', '..k..'], x - 2, y - 2, {k: [CREATURE_INK.gold, 1], K: [CREATURE_INK.white, 0]}),
};

const CREATURE_HOBBIES = {
  blob: (layer, A, frame) => { const r = 1 + (frame % 6) * 0.8; if (frame < 6) spriteRing(layer, A.face.x + 4 + r, A.face.mouth - r, r, r, CREATURE_INK.glass, 0); else spriteGlyph(layer, ['k.k', '.k.', 'k.k'], Math.round(A.face.x + 8), Math.round(A.face.mouth - 6), {k: [CREATURE_INK.glass, 0]}); },
  crab: (layer, A, frame) => { spriteEllipse(layer, A.cx, A.ground - 2, 3.5, 2.2, CREATURE_INK.cloud); if (frame % 2) spriteGlyph(layer, ['.k.', 'kKk', '.k.'], Math.round(A.cx + 2), Math.round(A.ground - 7), {k: [CREATURE_INK.gold, 1], K: [CREATURE_INK.white, 0]}); },
  jelly: (layer, A, frame) => [0, 1, 2].forEach(at => { const angle = (frame / 8 + at / 3) * Math.PI * 2; spriteEllipse(layer, A.cx + Math.cos(angle) * (A.rx + 4), A.top[1] - 3 + Math.sin(angle) * 3, 1.6, 1.6, [CREATURE_INK.teal, CREATURE_INK.pink, CREATURE_INK.gold][at]); }),
  owl: (layer, A, frame) => { spriteLine(layer, A.right[0], A.right[1], A.right[0] + 6, A.right[1] - 6, CREATURE_INK.wood, 1); spriteLine(layer, A.right[0] + 1, A.right[1] - 1, A.right[0] + 7, A.right[1] - 7, CREATURE_INK.metal, 1); CREATURE_STARS.slice(0, 5).forEach(([x, y], at) => { if ((at + frame) % 3) spritePut(layer, x, y % 18, spriteRamp(CREATURE_INK.white), 0); }); },
  sprout: (layer, A, frame) => { const [x, y] = [A.right[0] + 2, A.top[1] - 2]; spritePoly(layer, [[x, y], [x + 6, y], [x + 6, y + 5], [x, y + 5]], CREATURE_INK.blue); spriteLine(layer, x, y + 1, x - 4, y - 1, CREATURE_INK.blue, 1); for (let drop = 0; drop < 3; drop++) spritePut(layer, x - 4 - drop, y + (frame + drop * 2) % 7, spriteRamp(CREATURE_INK.glass), 0); },
};

const CREATURE_PROPS = {
  idle: () => {}, stretch: (layer, A, frame) => { if (frame === 2) propThought(layer, A, 0); },
  yawn: (layer, A, frame) => { if (frame >= 3 && frame <= 5) spriteGlyph(layer, ['k.k', '.k.'], Math.round(A.top[0] + 6), Math.round(A.top[1] - frame), {k: [CREATURE_INK.cloud, 1]}); spritePut(layer, A.top[0] - 6, A.top[1] - 2, spriteRamp(CREATURE_INK.cloud), 1); },
  lookaround: (layer, A, frame) => spriteGlyph(layer, ['kk', '.k', '..', '.k'], Math.round(A.top[0] + 5), Math.round(A.top[1] - 7 - (frame % 2)), {k: [CREATURE_INK.gold, 1]}),
  hobby: (layer, A, frame, scene) => CREATURE_HOBBIES[scene.species](layer, A, frame),
  thinking: propThought, asleep: propSleep,
  dream: (layer, A, frame, scene) => propDream(layer, A, frame, scene, 0), dream2: (layer, A, frame, scene) => propDream(layer, A, frame, scene, 1),
  sick: propThermometer, happy: (layer, A, frame) => propConfetti(layer, frame), sad: propRain, startled: propAlarm, timeout: propHourglass,
  writing: propKeyboard, reading: (layer, A, frame) => propBook(layer, A.cx, Math.min(A.left[1], A.right[1]) - 3, frame),
  running: propMachine, searching: propMagnifier, exam: propExam, lanes: propLanes, blueprint: propBlueprint, talking: propSpeech,
  pruning: propBroom, repair: propWrench, exploring: propMap, play: propBall, compacting: propScroll, downloading: propBox,
  waiting: propOrb, committing: propStamp,
};

/* ---------- one frame, a loop, and the moments ---------- */

function creaturePhaseIndex(name) {
  return CREATURE_PHASES.findIndex(phase => phase.name === name);
}

function creatureScene(spec) {
  const step = Math.max(1, Math.min(CREATURE_STEPS, Number(spec.step) || 1));
  const form = creatureForm(step).index;
  const lineage = form >= creatureFormIndex('adult') && CREATURE_LINEAGES[spec.lineage] ? spec.lineage : null;
  const colours = Object.assign({}, CREATURE_DATA.species[spec.species].colours, lineage ? {accent: CREATURE_LINEAGES[lineage].accent} : {});
  const frame = Number(spec.frame) || 0;
  const activity = CREATURE_ACTIVITIES[spec.activity] ? spec.activity : 'thinking';
  const pose = Object.assign({}, CREATURE_POSE, CREATURE_POSES[activity](frame % CREATURE_LOOP_FRAMES));
  return {species: spec.species, step, form, phase: growthPhase(step).index, lineage, colours, frame, activity, pose, spec};
}

function creatureBodyLayer(scene, cx = 32, ground = CREATURE_GROUND, scale = 1) {
  const layers = Object.assign(spriteLayers(), {over: spriteLayer()});
  const body = {form: scene.form, pose: scene.pose, colours: scene.colours, scale, cx, ground, frame: scene.frame % CREATURE_LOOP_FRAMES};
  const anchors = scene.form < 0 ? spriteEgg(layers, body, scene.step >= CREATURE_PHASES[1].from - 1) : SPRITE_SPECIES[scene.species](layers, body);
  if (anchors.face) spriteFace(layers.main, anchors.face, scene.pose, scene.colours.body, anchors.beak ? scene.colours.accent : null);
  if (scene.lineage) SPRITE_LINEAGE[scene.lineage].sign(layers, anchors, scene.colours, body);
  if (scene.lineage && scene.form >= creatureFormIndex('final')) SPRITE_LINEAGE[scene.lineage].final(layers, anchors, scene.colours, body);
  const layer = [layers.back, layers.main, layers.front, layers.over].map(spriteOutline).reduce(spriteOver);
  return {layer, anchors};
}

function creatureTintScene(layer, scene) {
  const phase = CREATURE_PHASES[scene.phase].name;
  if (phase === 'radiant') spriteTint(layer, '#ffffff', 0.22);
  if (phase === 'eternal') spriteTint(layer, CREATURE_IRIS[scene.frame % CREATURE_IRIS.length], 0.3);
  const tint = CREATURE_TINTS[scene.activity];
  if (tint) spriteTint(layer, tint[0], tint[1]);
  if (scene.spec.rare) spriteTint(layer, CREATURE_INK.gold, 0.25);
}

function creatureAuras(behind, front, layer, scene) {
  if (scene.phase < creaturePhaseIndex('adult')) return;
  scene.mask = spriteMask(layer);
  scene.peak = Math.floor(Math.max(0, scene.mask.indexOf(true)) / CREATURE_PIXELS);  // the highest row the creature fills
  SPRITE_AURAS.forEach(([name, place, draw]) => { if (scene.phase >= creaturePhaseIndex(name)) draw(place === 'behind' ? behind : front, scene); });
}

function creatureOverlays(front, scene) {
  if (scene.spec.rare) [0, 2, 4].forEach(at => {
    const angle = (scene.frame + at) / 8 * Math.PI * 2;
    spriteGlyph(front, ['.k.', 'kKk', '.k.'], scene.anchors.cx + Math.cos(angle) * (scene.anchors.rx + 6), scene.anchors.cy + Math.sin(angle) * (scene.anchors.ry + 4), {k: [CREATURE_INK.gold, 1], K: [CREATURE_INK.white, 0]});
  });
  if (scene.spec.overlay !== 'fireworks') return;
  [[14, 12, 0], [50, 10, 5], [32, 7, 10]].forEach(([x, y, start], at) => {
    const radius = ((scene.frame - start + CREATURE_FIREWORK_FRAMES) % CREATURE_FIREWORK_FRAMES) * 1.4;
    if (radius > 0 && radius < 10) spriteRing(front, x, y, radius, radius, CREATURE_CONFETTI[at * 2], radius < 6 ? 0 : 1, 2, at);
  });
}

function creatureRender(spec) {
  const scene = creatureScene(spec);
  const {layer, anchors} = creatureBodyLayer(scene);
  scene.anchors = anchors;
  creatureTintScene(layer, scene);
  const [behind, props, front] = [spriteLayer(), spriteLayer(), spriteLayer()];
  if (!spec.bare) {
    creatureAuras(behind, front, layer, scene);
    CREATURE_PROPS[scene.activity](props, anchors, scene.frame % CREATURE_LOOP_FRAMES, scene);
    creatureOverlays(front, scene);
  }
  return spriteImage([behind, layer, spriteOutline(props), spriteOutline(front)].reduce(spriteOver));
}

function creatureLoop(spec) {
  const frames = spec.overlay === 'fireworks' ? CREATURE_FIREWORK_FRAMES : CREATURE_LOOP_FRAMES;
  return Array.from({length: frames}, (_, frame) => creatureRender(Object.assign({}, spec, {frame})));
}

function momentMap(image, change) {
  const data = new Uint8ClampedArray(image.data);
  for (let at = 0; at < data.length; at += 4) change(data, at);
  return {width: image.width, height: image.height, data};
}

function momentFlash(image, amount) {
  return momentMap(image, (data, at) => { if (data[at + 3]) for (let part = 0; part < 3; part++) data[at + part] += (255 - data[at + part]) * amount; });
}

function momentDissolve(from, to, share) {
  return momentMap(from, (data, at) => {
    const pixel = at / 4;
    const x = pixel % from.width;
    const y = Math.floor(pixel / from.width);
    if ((CREATURE_BAYER[(y & 3) * 4 + (x & 3)] + 0.5) / 16 < share) data.set(to.data.subarray(at, at + 4), at);
  });
}

function momentBurst(image, radius) {
  const burst = momentMap(image, () => {});
  for (let spark = 0; spark < 16; spark++) {
    const angle = spark / 16 * Math.PI * 2;
    const x = Math.round(32 + Math.cos(angle) * radius);
    const y = Math.round(36 + Math.sin(angle) * radius * 0.8);
    if (x >= 0 && y >= 0 && x < image.width && y < image.height) burst.data.set(spark % 2 ? [255, 216, 74, 255] : [255, 255, 255, 255], (y * image.width + x) * 4);
  }
  return burst;
}

/* the old form flashes white, dissolves into the new one, and the new one bursts out */
function creatureEvolution(from, to) {
  const frames = [0.35, 0.7, 1].map(amount => momentFlash(from, amount));
  for (let share = 1; share <= 6; share++) frames.push(momentFlash(momentDissolve(from, to, share / 6), 0.8 - share * 0.12));
  [8, 14, 20].forEach(radius => frames.push(momentBurst(to, radius)));
  return frames;
}
"""

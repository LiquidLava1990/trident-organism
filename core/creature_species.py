"""The five species, the seven lineages and the layers past adult (P-48): part of the Home script, as text.

Each species function draws one body form into the creature's layers (see core.creature_sprite) and returns its
anchors. Forms 0 to 6 are baby, toddler, child, teen, adult, prime and final; every form adds parts of its own:

  blob    antenna, arms, a second antenna and feet, back spikes, spots and drips, a crystal crown
  crab    eye stalks and legs, a bigger claw, armour plates and rim spikes, long feelers, a crystal ridge
  jelly   more tentacles each form, a frill, a glowing core, a crown of fins, ribbons, a second bell
  owl     a face disc and ear tufts, chest marks, tail feathers, horns, spread wings and a plume
  sprout  leaves, leaf hands, roots, a flower, vines, a canopy with fruit

SPRITE_LINEAGE[lineage] has a signature part (sign) worn from the adult form and a part only its final form has
(final). SPRITE_AURAS are P-47's phase layers, each starting at the phase it names: behind ones are laid on the empty
pixels behind the creature, front ones over it.
"""

from __future__ import annotations

SPECIES_SCRIPT = r"""
/* ---------- parts more than one species uses ---------- */

function spriteSpike(layer, body, angle, length, width, colour) {
  const bx = body.cx + Math.cos(angle) * body.rx * 0.82;
  const by = body.cy + Math.sin(angle) * body.ry * 0.82;
  const [px, py] = [-Math.sin(angle) * width, Math.cos(angle) * width];
  spritePoly(layer, [[bx + px, by + py], [bx + Math.cos(angle) * length, by + Math.sin(angle) * length], [bx - px, by - py]], colour);
}

function spriteCrystal(layer, x, y, height, width, colour) {
  spritePoly(layer, [[x, y - height], [x + width, y - height * 0.45], [x + width * 0.6, y], [x - width * 0.6, y], [x - width, y - height * 0.45]], colour);
}

function spriteLeaf(layer, x, y, angle, length, width, colour) {
  const [dx, dy] = [Math.cos(angle), Math.sin(angle)];
  const middle = [x + dx * length * 0.5, y + dy * length * 0.5];
  spritePoly(layer, [[x, y], [middle[0] - dy * width, middle[1] + dx * width], [x + dx * length, y + dy * length], [middle[0] + dy * width, middle[1] - dx * width]], colour);
}

function spriteRing(layer, cx, cy, rx, ry, colour, tone, every = 1, phase = 0) {
  const count = Math.max(8, Math.round((rx + ry) * 3));
  for (let at = 0; at < count; at++) {
    const angle = at / count * Math.PI * 2;
    if ((at + phase) % every === 0) spritePut(layer, cx + Math.cos(angle) * rx, cy + Math.sin(angle) * ry, spriteRamp(colour), tone);
  }
}

function spriteWave(frame, shift) {
  return Math.sin((frame / 8 + shift) * Math.PI * 2);
}

/* ---------- blob ---------- */

function blobAntenna(layer, x, y, length, colours, lean, frame) {
  const tip = x + lean * 2 + spriteWave(frame, lean * 0.2) * 1.2;
  spriteLine(layer, x, y, tip, y - length, colours.body, 2);
  spriteEllipse(layer, tip + 0.5, y - length, 2.2, 2.2, colours.accent);
}

function blobSpots(layer, body, colours) {
  [[-0.5, -0.35, 1.6], [0.45, -0.5, 1.2], [-0.15, -0.62, 1], [0.62, 0.05, 1.3]].forEach(([x, y, r]) => {
    spriteEllipse(layer, body.cx + x * body.rx, body.cy + y * body.ry, r, r, colours.belly, 0);
  });
}

function blobBody(L, B) {
  const {form, pose, colours} = B;
  const body = spriteFrame(form, pose, B.scale, B.cx, B.ground, 1.05, 0.86);
  const {cx, cy, rx, ry} = body;
  if (form >= 1) blobAntenna(L.back, cx + rx * 0.25, cy - ry * 0.8, 4 + form * 1.4, colours, 1, B.frame);
  if (form >= 3) blobAntenna(L.back, cx - rx * 0.3, cy - ry * 0.8, 3 + form * 1.2, colours, -1, B.frame + 2);
  if (form >= 3) [-1, 1].forEach(side => spriteEllipse(L.back, cx + side * rx * 0.5, body.ground - 1.5, 3 + form * 0.3, 2.2, colours.body));
  if (form >= 4) [-2.4, -1.95, -1.2].forEach(angle => spriteSpike(L.back, body, angle, rx * 0.95 + form, 2.4, colours.extra));
  if (form >= 6) [[-5, 9], [0, 13], [5, 9]].forEach(([dx, height]) => spriteCrystal(L.back, cx + dx, cy - ry * 0.75, height, 3, colours.extra));
  if (form >= 5) [-1, 1].forEach(side => spriteEllipse(L.back, cx + side * rx * 0.92, cy + ry * 0.55, 2, 3.5, colours.body));
  spriteEllipse(L.main, cx, cy, rx, ry, colours.body);
  if (form >= 2) spriteEllipse(L.main, cx + 1, cy + ry * 0.4, rx * 0.55, ry * 0.42, colours.belly);
  if (form >= 5) blobSpots(L.main, body, colours);
  const anchors = spriteAnchors(body, pose, cy - ry * 0.12, rx * 0.36, 1.4 + form * 0.25, 3 + form * 0.25, true);
  if (form >= 2) [anchors.left, anchors.right].forEach(([x, y]) => spriteEllipse(L.front, x, y, 2.2 + form * 0.2, 2 + form * 0.2, colours.body));
  return anchors;
}

/* ---------- crab ---------- */

function crabLegs(layer, body, colours, form) {
  const pairs = form >= 5 ? 3 : form >= 2 ? 2 : form >= 1 ? 1 : 0;
  for (let leg = 0; leg < pairs; leg++) {
    [-1, 1].forEach(side => {
      const hip = [body.cx + side * body.rx * (0.35 + leg * 0.2), body.cy + body.ry * 0.5];
      const knee = [hip[0] + side * (3 + leg * 1.5), hip[1] - 1];
      spriteLine(layer, hip[0], hip[1], knee[0], knee[1], colours.body, 2);
      spriteLine(layer, knee[0], knee[1], knee[0] + side * 1.5, body.ground + 3, colours.body, 2);
    });
  }
}

function crabClaw(layer, x, y, size, side, colours) {
  spriteEllipse(layer, x, y, size, size * 0.9, colours.accent);
  spritePoly(layer, [[x - size * 0.3, y - size * 0.5], [x + side * size * 0.3, y - size * 1.9], [x + side * size * 0.9, y - size * 0.4]], colours.accent);
}

function crabBody(L, B) {
  const {form, pose, colours} = B;
  const body = spriteFrame(form, pose, B.scale, B.cx, B.ground - 3 - form * 0.4, 1.4, 0.62);
  const {cx, cy, rx, ry} = body;
  crabLegs(L.back, body, colours, form);
  const stalk = form >= 1 ? 3 + form * 0.7 : 0;
  if (stalk) [-1, 1].forEach(side => spriteLine(L.back, cx + side * rx * 0.3, cy - ry * 0.6, cx + side * rx * 0.3, cy - ry - stalk, colours.body, 2));
  if (form >= 5) [-1, 1].forEach(side => spriteLine(L.back, cx + side * rx * 0.15, cy - ry, cx + side * (rx * 0.6 + 6), cy - ry - stalk - 8 - spriteWave(B.frame, side * 0.25) * 1.5, colours.accent, 2));
  if (form >= 4) [-2.6, -2.1, -1.05, -0.55].forEach(angle => spriteSpike(L.back, body, angle, rx * 0.5 + 4, 1.8, colours.extra));
  if (form >= 6) [-6, 0, 6].forEach(dx => spriteCrystal(L.back, cx + dx, cy - ry * 0.7, dx ? 8 : 11, 2.6, colours.extra));
  spriteEllipse(L.main, cx, cy, rx, ry, colours.body);
  if (form >= 1) spriteEllipse(L.main, cx, cy + ry * 0.55, rx * 0.78, ry * 0.42, colours.belly);
  if (form >= 4) [-0.45, 0, 0.45].forEach(at => spriteLine(L.main, cx + at * rx, cy - ry * 0.92, cx + at * rx * 1.15, cy + ry * 0.1, colours.body, 2));
  const faceY = stalk ? cy - ry - stalk : cy - ry * 0.2;
  const anchors = spriteAnchors(body, pose, faceY, stalk ? rx * 0.3 : rx * 0.32, 1.4 + form * 0.2, cy + ry * 0.05 - faceY, false);
  const claw = 2.2 + form * 0.45;
  crabClaw(L.front, anchors.left[0], anchors.left[1], claw, -1, colours);
  crabClaw(L.front, anchors.right[0], anchors.right[1], form >= 3 ? claw * 1.35 : claw, 1, colours);
  return anchors;
}

/* ---------- jelly ---------- */

function jellyTentacles(layer, body, colours, form, frame) {
  const count = 2 + form;
  const length = 6 + form * 1.6;
  for (let at = 0; at < count; at++) {
    const x = body.cx - body.rx * 0.7 + at * (body.rx * 1.4 / Math.max(1, count - 1));
    let [px, py] = [x, body.cy + body.ry * 0.4];
    for (let segment = 1; segment <= 4; segment++) {
      const nx = x + spriteWave(frame, at * 0.21 + segment * 0.18) * 1.6;
      const ny = body.cy + body.ry * 0.4 + length * segment / 4;
      spriteLine(layer, px, py, nx, ny, colours.body, 2);
      [px, py] = [nx, ny];
    }
    spritePut(layer, px, py + 1, spriteRamp(colours.accent), 1);
  }
}

function jellyBody(L, B) {
  const {form, pose, colours} = B;
  const lift = 7 + form * 1.6;
  const body = spriteFrame(form, pose, B.scale, B.cx, B.ground - lift * 0.8, 1.1, 0.8);
  const {cx, cy, rx, ry} = body;
  jellyTentacles(L.back, body, colours, form, B.frame);
  if (form >= 5) [-1, 1].forEach(side => [0, 1].forEach(offset => spriteLine(L.back, cx + side * rx * 0.25 + offset, cy + ry * 0.4, cx + side * (rx * 0.35 + 2) + spriteWave(B.frame, side * 0.3) * 2.5 + offset, cy + ry * 0.4 + lift * 1.7, colours.accent, 1)));
  if (form >= 4) [-2.5, -2, -1.57, -1.14, -0.64].forEach(angle => spriteSpike(L.back, body, angle, rx * 0.45 + 3, 1.6, colours.extra));
  if (form >= 6) spriteEllipse(L.back, cx, cy - ry * 0.95, rx * 0.55, ry * 0.55, colours.extra, undefined, 0.4);
  spriteEllipse(L.main, cx, cy, rx, ry, colours.body, undefined, 0.45);
  if (form >= 3) spriteEllipse(L.main, cx - rx * 0.1, cy - ry * 0.35, rx * 0.4, ry * 0.3, colours.belly, 0);
  if (form >= 2) for (let at = -3; at <= 3; at++) spriteEllipse(L.main, cx + at * rx * 0.28, cy + ry * 0.42, 1.6, 1.3, colours.belly);
  const anchors = spriteAnchors(body, pose, cy - ry * 0.02, rx * 0.34, 1.4 + form * 0.22, 2.8 + form * 0.2, true);
  [anchors.left, anchors.right].forEach(([x, y], side) => {
    spriteLine(L.front, cx + (side ? 1 : -1) * rx * 0.55, cy + ry * 0.4, x, y, colours.body, 2);
    spriteEllipse(L.front, x, y, 1.6 + form * 0.15, 1.6 + form * 0.15, colours.accent);
  });
  return anchors;
}

/* ---------- owl ---------- */

function owlWing(layer, body, hand, side, form, colours) {
  const shoulder = [body.cx + side * body.rx * 0.82, body.cy - body.ry * 0.1];
  const tipX = (shoulder[0] + hand[0]) / 2;
  const tipY = (shoulder[1] + hand[1]) / 2 + 1;
  spriteEllipse(layer, tipX, tipY, 2.4 + form * 0.3, 4 + form * 0.6, colours.body);
  spriteLine(layer, tipX, tipY - 2, tipX + side, tipY + 2 + form * 0.4, colours.body, 2);
}

function owlBody(L, B) {
  const {form, pose, colours} = B;
  const body = spriteFrame(form, pose, B.scale, B.cx, B.ground - 1.5, 0.92, 1.0);
  const {cx, cy, rx, ry} = body;
  const tuft = form >= 1 ? 2.5 + form * 1.1 : 0;
  if (tuft) [-1, 1].forEach(side => spritePoly(L.back, [[cx + side * rx * 0.25, cy - ry * 0.8], [cx + side * rx * 0.85, cy - ry * 0.95 - tuft], [cx + side * rx * 0.8, cy - ry * 0.45]], form >= 5 ? colours.extra : colours.body));
  if (form >= 3) [-1, 0, 1].forEach(at => spritePoly(L.back, [[cx + at * 3 - 2, cy + ry * 0.6], [cx + at * 5, cy + ry + 3 + form * 0.5], [cx + at * 3 + 2, cy + ry * 0.6]], colours.body));
  if (form >= 6) [-1, 1].forEach(side => spritePoly(L.back, [[cx + side * rx * 0.6, cy - ry * 0.4], [cx + side * (rx + 13), cy - ry * 1.1], [cx + side * (rx + 11), cy + ry * 0.1], [cx + side * (rx + 6), cy + ry * 0.6], [cx + side * rx * 0.6, cy + ry * 0.3]], colours.body));
  if (form >= 6) [-3, 0, 3].forEach(dx => spriteLine(L.back, cx + dx * 0.6, cy - ry * 0.9, cx + dx, cy - ry - 7 - Math.abs(dx) * -0.5, colours.extra, 1));
  [-1, 1].forEach(side => spriteEllipse(L.back, cx + side * rx * 0.35, body.ground - 0.5, 2.2, 1.4, colours.accent));
  spriteEllipse(L.main, cx, cy, rx, ry, colours.body);
  if (form >= 2) spriteEllipse(L.main, cx, cy + ry * 0.38, rx * 0.58, ry * 0.5, colours.belly);
  if (form >= 4) [[-0.25, 0.2], [0.25, 0.2], [0, 0.48]].forEach(([x, y]) => spriteGlyph(L.main, ['k.k', '.k.'], Math.round(cx + x * rx) - 1, Math.round(cy + y * ry), {k: [colours.body, 2]}));
  const faceY = cy - ry * 0.28;
  if (form >= 1) [-1, 1].forEach(side => spriteEllipse(L.main, cx + side * rx * 0.4, faceY, rx * 0.42, ry * 0.36, colours.belly, 0));
  const anchors = spriteAnchors(body, pose, faceY, rx * 0.4, 1.9 + form * 0.33, 4, false);
  owlWing(L.front, body, anchors.left, -1, form, colours);
  owlWing(L.front, body, anchors.right, 1, form, colours);
  anchors.beak = true;
  return anchors;
}

/* ---------- sprout ---------- */

function sproutCrown(layer, body, colours, form, frame) {
  const top = [body.cx, body.cy - body.ry];
  const stem = 2 + form * 0.7;
  spriteLine(layer, top[0], top[1] + 1, top[0], top[1] - stem, colours.body, 2);
  const sway = spriteWave(frame, 0) * 0.15;
  spriteLeaf(layer, top[0], top[1] - stem, -0.6 + sway, 5 + form, 2 + form * 0.25, colours.body);
  if (form >= 1) spriteLeaf(layer, top[0], top[1] - stem, Math.PI + 0.6 + sway, 4 + form, 1.8 + form * 0.25, colours.body);
  if (form < 4) return;
  for (let petal = 0; petal < 5; petal++) {
    const angle = petal / 5 * Math.PI * 2 + frame * 0.05;
    spriteEllipse(layer, top[0] + Math.cos(angle) * 3.2, top[1] - stem - 2 + Math.sin(angle) * 3.2, 2.2, 2.2, colours.extra);
  }
  spriteEllipse(layer, top[0], top[1] - stem - 2, 1.6, 1.6, colours.accent, 0);
}

function sproutCanopy(layer, body, colours) {
  [[-9, -4, 6], [9, -4, 6], [-5, -10, 6.5], [5, -10, 6.5], [0, -14, 6]].forEach(([dx, dy, r]) => spriteEllipse(layer, body.cx + dx, body.cy - body.ry + dy, r, r * 0.85, colours.body));
  [[-8, -6], [7, -9], [-2, -15], [10, -2]].forEach(([dx, dy]) => spriteEllipse(layer, body.cx + dx, body.cy - body.ry + dy, 1.5, 1.5, colours.extra));
}

function sproutBody(L, B) {
  const {form, pose, colours} = B;
  const body = spriteFrame(form, pose, B.scale, B.cx, B.ground - (form >= 3 ? 2 : 0), 0.9, 1.0);
  const {cx, cy, rx, ry} = body;
  if (form >= 6) sproutCanopy(L.back, body, colours);
  sproutCrown(L.back, body, colours, form, B.frame);
  if (form >= 3) [-1, 0, 1].forEach(at => spriteLine(L.back, cx + at * rx * 0.3, cy + ry * 0.8, cx + at * (rx * 0.6 + 2), body.ground + 2, CREATURE_INK.wood, 2));
  spriteEllipse(L.main, cx, cy, rx, ry, colours.body);
  if (form >= 2) spriteEllipse(L.main, cx, cy + ry * 0.35, rx * 0.6, ry * 0.5, colours.belly);
  if (form >= 5) [[-0.8, -0.1, 0.4, 0.5], [0.8, -0.3, -0.3, 0.6]].forEach(([x0, y0, x1, y1]) => spriteLine(L.main, cx + x0 * rx, cy + y0 * ry, cx + x1 * rx, cy + y1 * ry, colours.body, 2));
  if (form >= 5) [[-0.8, -0.1], [0.8, -0.3]].forEach(([x, y]) => spriteLeaf(L.main, cx + x * rx, cy + y * ry, x < 0 ? Math.PI * 0.85 : 0.15, 4, 1.5, colours.belly));
  const anchors = spriteAnchors(body, pose, cy - ry * 0.15, rx * 0.36, 1.4 + form * 0.25, 3 + form * 0.25, true);
  if (form >= 2) [anchors.left, anchors.right].forEach(([x, y], side) => spriteLeaf(L.front, x - (side ? 2 : -2), y, side ? -0.3 : Math.PI + 0.3, 4 + form * 0.4, 1.6 + form * 0.2, colours.body));
  return anchors;
}

/* ---------- the egg ---------- */

function spriteEgg(L, B, cracked) {
  const tilt = [0, 1, 0, -1][B.frame % 4] * 0.6;
  const body = {cx: B.cx + tilt, cy: B.ground - 12, rx: 9, ry: 12, ground: B.ground, size: 0.6};
  spriteEllipse(L.main, body.cx, body.cy, body.rx, body.ry, CREATURE_INK.shell);
  [[-4, -5, 2.2], [3, -1, 2.6], [-2, 5, 2], [5, 6, 1.6], [1, -8, 1.4]].forEach(([dx, dy, r]) => spriteEllipse(L.main, body.cx + dx, body.cy + dy, r, r, B.colours.body));
  for (let at = -8; at <= 8; at++) spritePut(L.main, body.cx + at, body.cy + 1 + (at & 1), spriteRamp(B.colours.accent), 1);
  if (cracked) [[0, -12], [-2, -9], [1, -7], [-1, -4], [2, -2]].reduce((from, to) => (spriteLine(L.main, body.cx + from[0], body.cy + from[1], body.cx + to[0], body.cy + to[1], CREATURE_INK.eye, 1), to));
  return Object.assign(body, {face: null, top: [body.cx, body.cy - body.ry], left: [body.cx - 10, body.cy + 2], right: [body.cx + 10, body.cy + 2]});
}

const SPRITE_SPECIES = {blob: blobBody, crab: crabBody, jelly: jellyBody, owl: owlBody, sprout: sproutBody};

/* ---------- the lineages: a signature part from the adult form, a part of its own in the final form ---------- */

function lineageSpectacles(layer, A, colour) {
  [-1, 1].forEach(side => spriteRing(layer, A.face.x + side * A.face.gap, A.face.y + 0.3, A.face.size + 0.9, A.face.size + 1.1, colour, 1));
  spriteLine(layer, A.face.x - A.face.gap + A.face.size + 1, A.face.y, A.face.x + A.face.gap - A.face.size - 1, A.face.y, colour, 1);
}

function lineageBook(layer, x, y, colour) {
  spritePoly(layer, [[x - 5, y], [x, y + 1.5], [x + 5, y], [x + 5, y + 4], [x, y + 5.5], [x - 5, y + 4]], CREATURE_INK.paper);
  spriteLine(layer, x, y + 1.5, x, y + 5.5, colour, 2);
}

function lineageScarf(layer, A, colour, frame) {
  const y = Math.max(A.face.mouth + 3, A.face.y + A.face.size + 5);
  spriteEllipse(layer, A.cx, y, A.rx * 0.7, 1.5, colour);
  spritePoly(layer, [[A.cx + A.rx * 0.4, y], [A.cx + A.rx + 4, y + 2 + spriteWave(frame, 0) * 2], [A.cx + A.rx + 3, y + 5 + spriteWave(frame, 0.2) * 2], [A.cx + A.rx * 0.3, y + 2]], colour);
}

function lineageWings(layer, A, colour, frame) {
  const flap = spriteWave(frame, 0) * 2;
  [-1, 1].forEach(side => spritePoly(layer, [[A.cx + side * A.rx * 0.4, A.cy - A.ry * 0.3], [A.cx + side * (A.rx + 14), A.cy - A.ry - 6 + flap], [A.cx + side * (A.rx + 12), A.cy - 2 + flap],
    [A.cx + side * (A.rx + 7), A.cy + 2 + flap], [A.cx + side * A.rx * 0.5, A.cy + A.ry * 0.2]], colour));
}

function lineageTail(layer, A, colour, stripe, angle) {
  for (let at = 0; at < 6; at++) {
    const x = A.cx + Math.cos(angle) * (A.rx * 0.8 + at * 2.2);
    const y = A.cy + A.ry * 0.5 - at * 2.2 * Math.abs(Math.sin(angle)) - at;
    spriteEllipse(layer, x, y, 2.2, 2.2, at % 2 ? stripe : colour);
  }
}

function lineageOrbs(layer, A, colour, frame) {
  const orbs = [[-1, -1], [1, -1], [-1, 0.6], [1, 0.6]].map(([sx, sy], at) => [A.cx + sx * (A.rx + 7), A.cy + sy * (A.ry + 4) + spriteWave(frame, at * 0.25) * 1.5]);
  orbs.forEach((orb, at) => spriteLine(layer, orb[0], orb[1], orbs[(at + 1) % 4][0], orbs[(at + 1) % 4][1], colour, 0));
  orbs.forEach(([x, y]) => spriteEllipse(layer, x, y, 2.4, 2.4, colour));
}

function lineageFlask(layer, x, y, colour) {
  spriteRect(layer, x - 0.8, y - 5, 1.6, 2.2, CREATURE_INK.glass, 0);
  spriteEllipse(layer, x, y, 2.8, 2.8, CREATURE_INK.glass, 0);
  spriteEllipse(layer, x, y + 0.8, 2.2, 1.6, colour);
}

const SPRITE_LINEAGE = {
  scholar: {
    sign: (L, A, C) => lineageSpectacles(L.over, A, C.accent),
    final: (L, A, C, B) => { spriteRing(L.back, A.cx, A.cy, A.rx + 6, A.ry + 5, C.accent, 0, 2, B.frame % 2); lineageBook(L.over, A.top[0], A.top[1] - 9 + spriteWave(B.frame, 0), C.accent); },
  },
  wanderer: {
    sign: (L, A, C, B) => lineageScarf(L.over, A, C.accent, B.frame),
    final: (L, A, C, B) => lineageWings(L.back, A, C.accent, B.frame),
  },
  guardian: {
    sign: (L, A, C) => [-1, 1].forEach(side => spritePoly(L.over, [[A.cx + side * A.rx * 0.45, A.cy - A.ry * 0.55], [A.cx + side * (A.rx + 2), A.cy - A.ry * 0.5], [A.cx + side * (A.rx + 1), A.cy - A.ry * 0.05], [A.cx + side * A.rx * 0.6, A.cy - A.ry * 0.15]], C.accent)),
    final: (L, A, C) => {
      spritePoly(L.over, [[A.cx - 5, A.cy + 1], [A.cx + 5, A.cy + 1], [A.cx + 5, A.cy + 6], [A.cx, A.cy + 10], [A.cx - 5, A.cy + 6]], C.accent);
      spriteGlyph(L.over, ['.k.', 'kkk', '.k.'], Math.round(A.cx) - 1, Math.round(A.cy) + 3, {k: [CREATURE_INK.gold, 0]});
      [-1, 1].forEach(side => spriteSpike(L.back, A, -Math.PI / 2 + side * 0.45, A.ry * 0.5 + 9, 2.2, CREATURE_INK.metal));
    },
  },
  trickster: {
    sign: (L, A, C) => lineageTail(L.back, A, C.accent, C.belly, -0.5),
    final: (L, A, C) => {
      [-0.2, -1.0].forEach(angle => lineageTail(L.back, A, C.accent, C.belly, angle));
      lineageTail(L.back, A, C.accent, C.belly, Math.PI + 0.5);
      spriteGlyph(L.over, ['.k.', 'kkk', '.k.'], Math.round(A.face.x + A.face.gap + 2), Math.round(A.face.mouth) - 2, {k: [CREATURE_INK.gold, 0]});
    },
  },
  weaver: {
    sign: (L, A, C) => { spriteRect(L.back, A.cx - A.rx - 2, A.cy - 5, 5, 7, CREATURE_INK.wood); spriteLine(L.over, A.cx - A.rx, A.cy - 2, A.left[0], A.left[1], C.accent, 0); },
    final: (L, A, C, B) => lineageOrbs(L.back, A, C.accent, B.frame),
  },
  alchemist: {
    sign: (L, A, C) => lineageFlask(L.over, A.cx - A.rx * 0.55, A.cy + A.ry * 0.55, C.accent),
    final: (L, A, C, B) => {
      spritePoly(L.over, [[A.face.x, A.face.y - A.face.size - 5], [A.face.x + 2, A.face.y - A.face.size - 3], [A.face.x, A.face.y - A.face.size - 1], [A.face.x - 2, A.face.y - A.face.size - 3]], C.accent, 0);
      [0, 1, 2].forEach(at => spriteRing(L.over, A.cx + (at - 1) * 8, A.top[1] - 4 - ((B.frame + at * 3) % 8), 1.5, 1.5, CREATURE_INK.glass, 0));
    },
  },
  sentinel: {
    sign: (L, A, C) => { spriteRect(L.over, A.face.x - A.face.gap - 1, A.face.y - A.face.size - 3, A.face.gap * 2 + 2, 1.6, C.accent); spritePut(L.over, A.face.x, A.face.y - A.face.size - 3, spriteRamp(CREATURE_INK.red), 0); },
    final: (L, A, C) => {
      spritePoly(L.over, [[A.cx, A.cy + A.ry * 0.35], [A.cx + 2.5, A.cy + A.ry * 0.35 + 2.5], [A.cx, A.cy + A.ry * 0.35 + 5], [A.cx - 2.5, A.cy + A.ry * 0.35 + 2.5]], C.accent, 0);
      [-0.5, 0, 0.5].forEach(turn => spriteSpike(L.back, A, -Math.PI / 2 + turn, A.ry * 0.4 + 10, 1.8, C.accent));
    },
  },
};

/* ---------- the layers past adult (P-47), at the new resolution ---------- */

function auraRing(mask, from, to) {
  const near = new Uint8Array(mask.length);
  let edge = mask.map((on, at) => (on ? at : -1)).filter(at => at >= 0);
  edge.forEach(at => { near[at] = 255; });
  for (let distance = 1; distance <= to; distance++) {
    const next = [];
    edge.forEach(at => [at - 1, at + 1, at - CREATURE_PIXELS, at + CREATURE_PIXELS].forEach(other => {
      if (other >= 0 && other < near.length && !near[other] && Math.abs((other % CREATURE_PIXELS) - (at % CREATURE_PIXELS)) <= 1) { near[other] = distance; next.push(other); }
    }));
    edge = next;
  }
  return Array.from(near, (distance, at) => (distance >= from && distance <= to ? at : -1)).filter(at => at >= 0);
}

function auraDots(layer, points, colour, tone, keep) {
  const ramp = spriteRamp(colour);
  points.forEach(at => { if (keep(at % CREATURE_PIXELS, Math.floor(at / CREATURE_PIXELS))) spritePut(layer, at % CREATURE_PIXELS, Math.floor(at / CREATURE_PIXELS), ramp, tone); });
}

function auraStarsAt(count) {
  let seed = 7;
  return Array.from({length: count}, () => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    const x = seed % CREATURE_PIXELS;
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return [x, seed % 40];
  });
}

const CREATURE_STARS = auraStarsAt(28);

const SPRITE_AURAS = [
  ['cosmic', 'behind', (layer, scene) => spriteEach(0, 0, CREATURE_PIXELS - 1, CREATURE_PIXELS - 1, (x, y) => {
    const cloud = Math.sin(x * 0.19 + scene.frame * 0.5) + Math.cos(y * 0.23 - scene.frame * 0.4) + Math.sin((x + y) * 0.11);
    if (cloud > 1.2 && CREATURE_BAYER[(y & 3) * 4 + (x & 3)] < (cloud - 1.2) * 14) spritePut(layer, x, y, spriteRamp(y < 30 ? CREATURE_INK.violet : CREATURE_INK.pink), 2);
  })],
  ['radiant', 'behind', (layer, scene) => {
    for (let ray = 0; ray < 12; ray++) {
      const angle = ray / 12 * Math.PI * 2 + 0.13;
      const reach = scene.anchors.rx + 6 + ((ray + scene.frame) % 3) * 3;
      for (let along = scene.anchors.rx + 2; along < reach; along += 1) spritePut(layer, scene.anchors.cx + Math.cos(angle) * along, scene.anchors.cy + Math.sin(angle) * along, spriteRamp(CREATURE_INK.gold), along % 2 ? 0 : 1);
    }
  }],
  ['astral', 'behind', (layer, scene) => {
    const shown = scene.phase >= creaturePhaseIndex('eternal') ? CREATURE_STARS : CREATURE_STARS.slice(0, 14);
    shown.forEach(([x, y], at) => { if ((at + scene.frame) % 4) spriteGlyph(layer, at % 5 ? ['k'] : ['.k.', 'kKk', '.k.'], x, y, {k: [CREATURE_INK.white, 1], K: [CREATURE_INK.white, 0]}); });
  }],
  ['celestial', 'behind', (layer, scene) => {
    const y = Math.max(4, scene.peak - 3);
    spriteRing(layer, scene.anchors.cx, y, 8, 2.4, CREATURE_INK.gold, 1);
    spriteRing(layer, scene.anchors.cx, y, 8, 2.4, CREATURE_INK.white, 0, 8, scene.frame);
  }],
  ['titan', 'behind', (layer, scene) => {
    const reach = 4 + (scene.frame % 8) * 3.5;
    [-1, 1].forEach(side => [0, 2, 4].forEach(back => spritePut(layer, scene.anchors.cx + side * (reach - back), CREATURE_GROUND + 2 - (back ? 0 : 1), spriteRamp(CREATURE_INK.cloud), back ? 2 : 1)));
  }],
  ['sage', 'behind', (layer, scene) => auraDots(layer, auraRing(scene.mask, 4, 4), scene.colours.belly, 0, (x, y) => (x + y * 2 + scene.frame) % 3 === 0)],
  ['adult', 'behind', (layer, scene) => auraDots(layer, auraRing(scene.mask, 2, 2), scene.colours.accent, 0, (x, y) => (x + y + scene.frame) % 2 === 0)],
  ['elder', 'front', (layer, scene) => spritePoly(layer, [[scene.anchors.face.x, scene.anchors.face.y - scene.anchors.face.size - 4.5], [scene.anchors.face.x + 1.8, scene.anchors.face.y - scene.anchors.face.size - 2.7], [scene.anchors.face.x, scene.anchors.face.y - scene.anchors.face.size - 0.9], [scene.anchors.face.x - 1.8, scene.anchors.face.y - scene.anchors.face.size - 2.7]], scene.colours.extra, 0)],
  ['ancient', 'front', (layer, scene) => [0, Math.PI].forEach(shift => {
    const angle = scene.frame / 8 * Math.PI * 2 + shift;
    spriteGlyph(layer, ['.k.', 'kKk', '.k.'], scene.anchors.cx + Math.cos(angle) * (scene.anchors.rx + 7) - 1, scene.anchors.cy + Math.sin(angle) * (scene.anchors.ry * 0.5 + 5) - 1, {k: [CREATURE_INK.gold, 1], K: [CREATURE_INK.white, 0]});
  })],
  ['mythic', 'front', (layer, scene) => {
    const [x, y] = scene.anchors.top;
    spritePoly(layer, [[x - 5, y + 1], [x - 5, y - 4], [x - 2.5, y - 1.5], [x, y - 5.5], [x + 2.5, y - 1.5], [x + 5, y - 4], [x + 5, y + 1]], CREATURE_INK.gold);
    spritePut(layer, x, y - 1, spriteRamp(CREATURE_INK.red), 0);
  }],
];
"""

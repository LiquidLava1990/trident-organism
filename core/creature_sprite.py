"""The creature's procedural sprite engine (P-48): part of the Home script, as text (core.creature_page joins it in).

Every frame is CREATURE_PIXELS by CREATURE_PIXELS logical pixels. Shapes (ellipses, polygons, lines and small glyphs) are
filled into a layer of colour ramps: each pixel keeps a ramp (a colour in four shades: highlight, base, shadow and the
dark outline) and the shade it shows. Shapes are shaded with light from the top left, the edge between two shades is
ordered-dithered (a 4 by 4 Bayer matrix), and every layer gets a one-pixel dark outline before it is laid over the one
behind it, so the parts of a body read as parts. The creature is three layers (back, body, front), the props and the
phase layers are more; spriteImage turns the result into RGBA pixels.

The species are parametric bodies: SPRITE_SPECIES[species] draws the body of a form (0 baby to 6 final, -1 is the egg)
from the size the form gives, the pose the activity gives and the colours of the species (the lineage's accent from the
adult form on), and returns its anchors: where the head, the face and the two hands are, so props and the lineage's
signature parts sit on any species. SPRITE_LINEAGE[lineage] draws a lineage's signature part (adult and prime) and its
final-form part. SPRITE_AURAS are P-47's layers past adult, drawn at the new resolution.
"""

from __future__ import annotations

SPRITE_SCRIPT = r"""
/* ---------- P-48 sprite engine: layers of shaded colour ramps ---------- */
const CREATURE_PIXELS = 64;
const CREATURE_GROUND = 59;
const CREATURE_LINE = 3;  // the outline shade of a ramp
const CREATURE_BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
const CREATURE_RAMPS = [];
const CREATURE_RAMP_INDEX = new Map();
const CREATURE_INK = {paper: '#f3eee0', wood: '#b9824e', metal: '#9fb0c8', dark: '#2b3245', red: '#ff5d5d', glass: '#8fd8ff',
  gold: '#ffd84a', leaf: '#4ad66d', blue: '#5b9dff', white: '#f7f9ff', pink: '#ff9ad5', violet: '#b48cff', teal: '#3dd6c6',
  cloud: '#c9d3e6', eye: '#151a28', shell: '#e9edf6', rain: '#7fb2ff', night: '#26304a'};
const CREATURE_FORM_SIZE = [0.62, 0.72, 0.82, 0.9, 1, 1.08, 1.16];  // the body's size per form, baby to final

function spriteRgb(hex) {
  return [1, 3, 5].map(at => parseInt(hex.slice(at, at + 2), 16));
}

function spriteMix(rgb, other, amount) {
  return rgb.map((value, at) => Math.round(value + (other[at] - value) * amount));
}

function spriteAddRamp(key, shades) {
  CREATURE_RAMP_INDEX.set(key, CREATURE_RAMPS.length);
  CREATURE_RAMPS.push(shades);
  return CREATURE_RAMPS.length - 1;
}

function spriteRamp(hex) {
  if (CREATURE_RAMP_INDEX.has(hex)) return CREATURE_RAMP_INDEX.get(hex);
  const base = spriteRgb(hex);
  return spriteAddRamp(hex, [spriteMix(base, [255, 255, 255], 0.42), base, spriteMix(base, [10, 12, 30], 0.36), spriteMix(base, [6, 8, 18], 0.8)]);
}

function spriteTintRamp(ramp, hex, amount) {
  const key = ramp + '|' + hex + '|' + amount;
  if (CREATURE_RAMP_INDEX.has(key)) return CREATURE_RAMP_INDEX.get(key);
  const target = spriteRgb(hex);
  return spriteAddRamp(key, CREATURE_RAMPS[ramp].map(shade => spriteMix(shade, target, amount)));
}

function spriteLayer() {
  const size = CREATURE_PIXELS * CREATURE_PIXELS;
  return {ink: new Int16Array(size).fill(-1), tone: new Uint8Array(size)};
}

function spritePut(layer, x, y, ramp, tone) {
  const across = Math.floor(x);
  const down = Math.floor(y);
  if (across < 0 || down < 0 || across >= CREATURE_PIXELS || down >= CREATURE_PIXELS) return;
  layer.ink[down * CREATURE_PIXELS + across] = ramp;
  layer.tone[down * CREATURE_PIXELS + across] = tone;
}

/* light from the top left, a little rounding, and a dithered edge between the shades */
function spriteTone(nx, ny, x, y) {
  const light = 0.62 - 0.42 * nx - 0.5 * ny - 0.2 * (nx * nx + ny * ny);
  const value = light + (CREATURE_BAYER[(y & 3) * 4 + (x & 3)] / 16 - 0.47) * 0.32;
  if (value > 0.98) return 0;
  return value > 0.3 ? 1 : 2;
}

function spriteEach(x0, y0, x1, y1, visit) {
  const right = Math.min(CREATURE_PIXELS - 1, Math.ceil(x1));
  const bottom = Math.min(CREATURE_PIXELS - 1, Math.ceil(y1));
  for (let y = Math.max(0, Math.floor(y0)); y <= bottom; y++) {
    for (let x = Math.max(0, Math.floor(x0)); x <= right; x++) visit(x, y);
  }
}

/* an ellipse; cut (from -1 at the top to 1 at the bottom) leaves out what lies below it, for a jelly's bell */
function spriteEllipse(layer, cx, cy, rx, ry, colour, tone, cut = 1) {
  const ramp = spriteRamp(colour);
  spriteEach(cx - rx, cy - ry, cx + rx, cy + ry, (x, y) => {
    const nx = (x + 0.5 - cx) / rx;
    const ny = (y + 0.5 - cy) / ry;
    if (nx * nx + ny * ny <= 1 && ny <= cut) spritePut(layer, x, y, ramp, tone === undefined ? spriteTone(nx, ny, x, y) : tone);
  });
}

function spriteInside(points, px, py) {
  let inside = false;
  for (let at = 0, before = points.length - 1; at < points.length; before = at++) {
    const [xa, ya] = points[at];
    const [xb, yb] = points[before];
    if ((ya > py) !== (yb > py) && px < (xb - xa) * (py - ya) / (yb - ya) + xa) inside = !inside;
  }
  return inside;
}

function spritePoly(layer, points, colour, tone) {
  const xs = points.map(point => point[0]);
  const ys = points.map(point => point[1]);
  const [left, right, top, bottom] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const ramp = spriteRamp(colour);
  spriteEach(left, top, right, bottom, (x, y) => {
    if (!spriteInside(points, x + 0.5, y + 0.5)) return;
    const nx = (x + 0.5 - left) / Math.max(1, right - left) * 2 - 1;
    const ny = (y + 0.5 - top) / Math.max(1, bottom - top) * 2 - 1;
    spritePut(layer, x, y, ramp, tone === undefined ? spriteTone(nx * 0.8, ny * 0.8, x, y) : tone);
  });
}

function spriteLine(layer, x0, y0, x1, y1, colour, tone = 1) {
  const ramp = spriteRamp(colour);
  const steps = Math.max(1, Math.ceil(Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0))));
  for (let at = 0; at <= steps; at++) spritePut(layer, x0 + (x1 - x0) * at / steps, y0 + (y1 - y0) * at / steps, ramp, tone);
}

function spriteRect(layer, x, y, width, height, colour, tone) {
  spritePoly(layer, [[x, y], [x + width, y], [x + width, y + height], [x, y + height]], colour, tone);
}

/* rows of keys; keys maps a key to [colour, shade] */
function spriteGlyph(layer, rows, x, y, keys) {
  rows.forEach((row, down) => [...row].forEach((key, across) => {
    if (keys[key]) spritePut(layer, x + across, y + down, spriteRamp(keys[key][0]), keys[key][1]);
  }));
}

function spriteNear(layer, at) {
  const x = at % CREATURE_PIXELS;
  const around = [x > 0 ? at - 1 : -1, x < CREATURE_PIXELS - 1 ? at + 1 : -1, at - CREATURE_PIXELS, at + CREATURE_PIXELS];
  for (const near of around) {
    if (near >= 0 && near < layer.ink.length && layer.ink[near] >= 0 && layer.tone[near] !== CREATURE_LINE) return layer.ink[near];
  }
  return -1;
}

function spriteOutline(layer) {
  const found = [];
  for (let at = 0; at < layer.ink.length; at++) {
    if (layer.ink[at] < 0 && spriteNear(layer, at) >= 0) found.push(at, spriteNear(layer, at));
  }
  for (let at = 0; at < found.length; at += 2) {
    layer.ink[found[at]] = found[at + 1];
    layer.tone[found[at]] = CREATURE_LINE;
  }
  return layer;
}

function spriteOver(below, above) {
  for (let at = 0; at < above.ink.length; at++) {
    if (above.ink[at] >= 0) {
      below.ink[at] = above.ink[at];
      below.tone[at] = above.tone[at];
    }
  }
  return below;
}

function spriteTint(layer, hex, amount) {
  if (!hex || !amount) return layer;
  for (let at = 0; at < layer.ink.length; at++) if (layer.ink[at] >= 0) layer.ink[at] = spriteTintRamp(layer.ink[at], hex, amount);
  return layer;
}

function spriteMask(layer) {
  return Array.from(layer.ink, ink => ink >= 0);
}

function spriteImage(layer) {
  const data = new Uint8ClampedArray(CREATURE_PIXELS * CREATURE_PIXELS * 4);
  for (let at = 0; at < layer.ink.length; at++) {
    if (layer.ink[at] < 0) continue;
    data.set(CREATURE_RAMPS[layer.ink[at]][layer.tone[at]], at * 4);
    data[at * 4 + 3] = 255;
  }
  return {width: CREATURE_PIXELS, height: CREATURE_PIXELS, data};
}

/* ---------- faces, shared by every species ---------- */

const CREATURE_MOUTHS = {
  smile: ['k...k', '.kkk.'], grin: ['kkkkk', 'kpppk', '.kkk.'], o: ['.kk.', 'kppk', '.kk.'], flat: ['.kkk.'],
  frown: ['.kkk.', 'k...k'], wavy: ['.k.k.', 'k.k.k'], open: ['.kkk.', 'kpppk', '.kkk.'],
};

function spriteEyeShape(layer, ex, ey, size, kind) {
  const ink = CREATURE_INK.eye;
  if (kind === 'closed') return spriteLine(layer, ex - size, ey + 0.5, ex + size, ey + 0.5, ink, 1);
  if (kind === 'sad') return spriteLine(layer, ex - size, ey, ex + size, ey + 1, ink, 1);
  if (kind === 'happy') {
    spriteLine(layer, ex - size, ey + 1, ex, ey - 1, ink, 1);
    return spriteLine(layer, ex, ey - 1, ex + size, ey + 1, ink, 1);
  }
  if (kind === 'x') {
    spriteLine(layer, ex - size, ey - size, ex + size, ey + size, ink, 1);
    return spriteLine(layer, ex - size, ey + size, ex + size, ey - size, ink, 1);
  }
  return null;
}

function spriteEye(layer, ex, ey, size, pose, lid) {
  if (spriteEyeShape(layer, ex, ey, size, pose.eyes) !== null) return;
  const wide = pose.eyes === 'wide' ? 0.8 : 0;
  spriteEllipse(layer, ex, ey, size + wide, size + 0.7 + wide, CREATURE_INK.white, 1);
  const pupil = Math.max(0.9, size * (pose.eyes === 'wide' ? 0.4 : 0.62));
  const px = ex + pose.look * size * 0.45;
  const py = ey + pose.up * size * 0.45 + 0.3;
  spriteEllipse(layer, px, py, pupil, pupil + 0.3, CREATURE_INK.eye, 1);
  spritePut(layer, px - pupil * 0.5, py - pupil * 0.6, spriteRamp(CREATURE_INK.white), 0);
  if (pose.eyes === 'sleepy') spriteRect(layer, ex - size - 1, ey - size - 1.5, size * 2 + 2, size + 1.5, lid, 1);
}

function spriteFace(layer, face, pose, lid, beak) {
  [-1, 1].forEach(side => spriteEye(layer, face.x + side * face.gap, face.y, face.size, pose, lid));
  const rows = CREATURE_MOUTHS[pose.mouth] || CREATURE_MOUTHS.smile;
  if (beak) return spriteBeak(layer, face, pose, beak);
  spriteGlyph(layer, rows, Math.round(face.x - rows[0].length / 2), Math.round(face.mouth), {k: [CREATURE_INK.eye, 1], p: [CREATURE_INK.pink, 1]});
  if (face.blush) [-1, 1].forEach(side => spriteRect(layer, face.x + side * (face.gap + face.size) - 1, face.mouth - 1, 2, 0.9, CREATURE_INK.pink, 1));
}

function spriteBeak(layer, face, pose, colour) {
  const open = ['o', 'open', 'grin'].includes(pose.mouth) ? 1.5 : 0;
  const top = face.y + face.size * 0.6;
  spritePoly(layer, [[face.x - 2, top], [face.x + 2, top], [face.x, top + 3]], colour);
  if (open) spritePoly(layer, [[face.x - 1.5, top + 2.5], [face.x + 1.5, top + 2.5], [face.x, top + 3 + open]], colour, 2);
}

/* ---------- the body plan every species shares: size, place, hands ---------- */

function spriteFrame(form, pose, scale, cx, ground, widthFactor, heightFactor) {
  const size = (CREATURE_FORM_SIZE[form] || CREATURE_FORM_SIZE[0]) * scale;
  const rx = 11.5 * size * widthFactor * (2 - pose.squash);
  const ry = 11.5 * size * heightFactor * pose.squash;
  return {size, rx, ry, cx: cx + pose.dx, cy: ground - ry + pose.dy, ground: ground + pose.dy};
}

function spriteHand(body, side, arm) {
  const rest = [body.cx + side * (body.rx + 0.5), body.cy + body.ry * 0.35];
  const front = [body.cx + side * body.rx * 0.55, body.cy + body.ry * 0.3];
  const up = [body.cx + side * (body.rx + 1.5), body.cy - body.ry * 0.75];
  const [from, to, amount] = arm <= 1 ? [rest, front, arm] : [front, up, arm - 1];
  return [from[0] + (to[0] - from[0]) * amount, from[1] + (to[1] - from[1]) * amount];
}

function spriteAnchors(body, pose, faceY, gap, eye, mouthBelow, blush) {
  const face = {x: body.cx + pose.look * 0.6, y: faceY, gap, size: eye, mouth: faceY + mouthBelow, blush};
  return Object.assign(body, {face, top: [body.cx, body.cy - body.ry], left: spriteHand(body, -1, pose.armL), right: spriteHand(body, 1, pose.armR)});
}

function spriteLayers() {
  return {back: spriteLayer(), main: spriteLayer(), front: spriteLayer()};
}
"""

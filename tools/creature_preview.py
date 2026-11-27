"""Write a local HTML page that shows the creature art (P-48), animated, so it can be looked at without the organism.

The page holds every species in every body form (the egg and forms baby to final) with one lineage, and every activity
loop of one species, all moving with one timer. It runs the same Home script the dashboard serves (core.creature_page),
needs nothing from outside and is not imported by the core.

    python tools/creature_preview.py [--lineage scholar] [--species blob] [--out PATH]

It prints the path of the page it wrote; open that file in a browser.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.creature_art import ACTIVITIES, FORMS, LINEAGES, SPECIES  # noqa: E402
from core.creature_page import CREATURE_SCRIPT  # noqa: E402

PREVIEW_STYLE = """<style>
body{margin:24px;background:#0f131c;color:#e7ecf5;font:14px/1.4 system-ui,sans-serif}
h2{font-size:16px;margin:24px 0 8px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px}
figure{margin:0;padding:8px;border:1px solid #232b3b;border-radius:8px;text-align:center}
canvas{width:128px;height:128px;image-rendering:pixelated;image-rendering:crisp-edges}
figcaption{font-size:12px;color:#a8b4c8}
</style>"""

PREVIEW_SCRIPT = r"""<script>
'use strict';
const PREVIEW = @@PREVIEW@@;
const previewLoops = [];

function previewCell(grid, caption, spec) {
  const figure = document.createElement('figure');
  const canvas = document.createElement('canvas');
  canvas.width = CREATURE_PIXELS;
  canvas.height = CREATURE_PIXELS;
  const label = document.createElement('figcaption');
  label.textContent = caption;
  figure.append(canvas, label);
  document.getElementById(grid).append(figure);
  const context = canvas.getContext('2d');
  const frames = creatureLoop(spec).map(image => {
    const target = context.createImageData(image.width, image.height);
    target.data.set(image.data);
    return target;
  });
  previewLoops.push({context, frames});
}

function previewBuild() {
  for (const species of PREVIEW.species) {
    previewCell('forms', species + ' egg', {species, step: 1, lineage: null, activity: 'idle'});
    for (const form of PREVIEW.forms) previewCell('forms', species + ' ' + form.name, {species, step: form.from, lineage: PREVIEW.lineage, activity: 'idle'});
  }
  const step = PREVIEW.forms.find(form => form.name === 'prime').from;
  for (const activity of PREVIEW.activities) {
    previewCell('loops', activity, {species: PREVIEW.loopSpecies, step, lineage: PREVIEW.lineage, activity, dreams: ['exam', 'play']});
  }
}

let previewFrame = 0;
function previewTick() {
  previewFrame++;
  for (const loop of previewLoops) loop.context.putImageData(loop.frames[previewFrame % loop.frames.length], 0, 0);
}

function isNumber(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

previewBuild();
previewTick();
setInterval(previewTick, Math.round(1000 / CREATURE_FPS));
</script>"""


def preview_page(lineage: str, loop_species: str) -> str:
    """The whole preview page as text."""
    data = {"species": list(SPECIES), "forms": [{"name": name, "from": start} for name, start in FORMS], "lineage": lineage,
            "activities": list(ACTIVITIES), "loopSpecies": loop_species}
    title = f"Creature preview: every form as a {LINEAGES[lineage]['label']}, every loop of the {loop_species}"
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Creature preview</title>" + PREVIEW_STYLE + "</head><body>"
            f"<h1>{html.escape(title)}</h1><h2>Body forms</h2><div class=\"grid\" id=\"forms\"></div>"
            "<h2>Activity loops</h2><div class=\"grid\" id=\"loops\"></div>"
            + CREATURE_SCRIPT + PREVIEW_SCRIPT.replace("@@PREVIEW@@", json.dumps(data)) + "</body></html>\n")


def main(argv: list[str] | None = None) -> Path:
    parser = argparse.ArgumentParser(description="Write an HTML page that shows the creature's forms and activity loops.")
    parser.add_argument("--lineage", choices=list(LINEAGES), default="scholar", help="the lineage the adult and later forms show")
    parser.add_argument("--species", choices=list(SPECIES), default="blob", help="the species whose activity loops are shown")
    parser.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "creature_preview.html", help="where to write the page")
    options = parser.parse_args(argv)
    options.out.write_text(preview_page(options.lineage, options.species), encoding="utf-8")
    print(options.out.resolve())
    return options.out


if __name__ == "__main__":
    main()

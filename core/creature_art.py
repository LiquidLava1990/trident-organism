"""The creature's data (P-46, P-47, P-48): species, growth, forms, lineages and activities. Data only.

The pixels are drawn by the procedural sprite engine in the Home script (core.creature_sprite): every species is a
parametric body built from ellipses and polygons, outlined and shaded from the top left. This module holds what the
core and the page both need, so each fact has one home:

  SPECIES     the five species: the label on the card and the colours the engine shades (body, belly, accent, extra)
  GROWTH      the growth curve: CREATURE_STEPS steps, the first needing FIRST_NEED wakes, the last LAST_NEED
  PHASES      the fifteen phases (name, first step); P-47's names and boundaries, unchanged
  FORMS       the seven body forms (name, first step): each draws a different body, not a scaled one
  LINEAGES    the seven lineages the core picks once at the adult phase (core.creature.decide_lineage), each with the
              accent colour it paints on the adult and later forms
  ACTIVITIES  every loop the creature plays and the plain words the status line says for it
  DOING       the one table from a live tool name or a wake's urge to an activity; anything else is "thinking"
  URGE_FIRST  the urges whose activity shows whatever tool the wake is using (an exam is an exam throughout)
  IDLE_LOOPS  the loops a long idle rotates through; DREAM_LOOPS the ones a long sleep rotates through
"""

from __future__ import annotations

SPECIES_ART: dict[str, dict[str, object]] = {
    "blob": {"label": "Antenna Blob", "colours": {"body": "#3dd6c6", "belly": "#9ff3e8", "accent": "#f5b84a", "extra": "#b48cff"}},
    "crab": {"label": "Crab Bot", "colours": {"body": "#5b9dff", "belly": "#c4dbff", "accent": "#ff6b6b", "extra": "#f5b84a"}},
    "jelly": {"label": "Drift Jelly", "colours": {"body": "#b48cff", "belly": "#e6d9ff", "accent": "#3dd6c6", "extra": "#ff9ad5"}},
    "owl": {"label": "Round Owl", "colours": {"body": "#e0a23c", "belly": "#ffe6b3", "accent": "#ff6b6b", "extra": "#3dd6c6"}},
    "sprout": {"label": "Sprout Sprite", "colours": {"body": "#3ecf8e", "belly": "#c6f5dd", "accent": "#f5b84a", "extra": "#ff8fb0"}},
}
SPECIES: tuple[str, ...] = tuple(SPECIES_ART)  # the species the core picks from, in this order

GROWTH: dict[str, int] = {"steps": 80, "first_need": 1, "last_need": 50000}
PHASES: tuple[tuple[str, int], ...] = (
    ("egg", 1), ("hatchling", 3), ("youngling", 7), ("juvenile", 13), ("adult", 22), ("elder", 28), ("sage", 34),
    ("ancient", 40), ("titan", 46), ("mythic", 53), ("celestial", 59), ("astral", 65), ("cosmic", 72), ("radiant", 77),
    ("eternal", 80),
)
FORMS: tuple[tuple[str, int], ...] = (
    ("baby", 3), ("toddler", 7), ("child", 13), ("teen", 18), ("adult", 22), ("prime", 34), ("final", 53),
)
ADULT_STEP = dict(PHASES)["adult"]

LINEAGES: dict[str, dict[str, str]] = {
    "scholar": {"label": "Scholar", "accent": "#5b7cff", "rule": "mostly EXAM or STUDY wakes"},
    "wanderer": {"label": "Wanderer", "accent": "#2fbf71", "rule": "mostly EXPLORE wakes"},
    "guardian": {"label": "Guardian", "accent": "#9aa7bd", "rule": "mostly PRUNE, TIDY or HEAL-REPAIR wakes"},
    "trickster": {"label": "Trickster", "accent": "#ff5fb8", "rule": "mostly PLAY wakes"},
    "weaver": {"label": "Weaver", "accent": "#a06bff", "rule": "mostly wakes with two or more lanes, or no clear lead"},
    "alchemist": {"label": "Alchemist", "accent": "#ffb02e", "rule": "mostly wakes that changed its own self/ workings"},
    "sentinel": {"label": "Sentinel", "accent": "#ffd84a", "rule": "a run of kept wakes with no revert, long enough"},
}

ACTIVITIES: dict[str, str] = {
    "idle": "idle", "stretch": "stretching", "yawn": "yawning", "lookaround": "looking around", "hobby": "busy with its hobby",
    "thinking": "thinking", "asleep": "asleep", "dream": "dreaming", "dream2": "dreaming",
    "sick": "sick", "happy": "happy", "sad": "sad", "startled": "startled", "timeout": "out of time",
    "writing": "writing code", "reading": "reading files", "running": "running Python", "searching": "searching the web",
    "exam": "taking an exam", "lanes": "working with its lanes", "blueprint": "drafting a core change",
    "talking": "talking to you", "pruning": "pruning", "repair": "repairing itself", "exploring": "exploring",
    "play": "playing", "compacting": "folding what it learned into memory", "downloading": "downloading",
    "waiting": "waiting for the model", "committing": "saving its work",
}

DOING: dict[str, str] = {
    # the tools of a wake (core.tools MAIN_TOOLS and CHAT_TOOLS) and the lent ones (core.pores)
    "list_dir": "reading", "read_file": "reading", "core_source": "reading",
    "write_file": "writing", "answer": "writing",
    "run_python": "running", "rea": "running",
    "spawn_lane": "lanes", "wait_lanes": "lanes",
    "tell_owner": "talking", "reply": "talking", "queue_work": "talking",
    "tune": "repair", "ask": "exploring", "finish": "committing",
    "cortex_checkout": "blueprint", "propose_core_change": "blueprint", "core_changes": "blueprint",
    "web_search": "searching", "web_read": "searching", "browser": "searching",
    "web_download": "downloading", "repo_clone": "downloading", "extract": "downloading",
    # the urges: the reflexes (core.vitals) and the built-in loops (core.loops), upper case as live.urge carries them
    "BIRTH": "exploring", "HEAL-REPAIR": "repair", "OWNER": "talking", "PRUNE": "pruning", "TIDY": "pruning",
    "IMPROVE": "writing", "EXPLORE": "exploring", "EXAM": "exam", "STUDY": "compacting", "PLAY": "play",
}
URGE_FIRST: tuple[str, ...] = ("EXAM", "PLAY", "PRUNE")
IDLE_LOOPS: tuple[str, ...] = ("idle", "stretch", "yawn", "lookaround", "hobby")
DREAM_LOOPS: tuple[str, ...] = ("asleep", "dream", "dream2")


def page_data() -> dict[str, object]:
    """Everything above, for the Home script."""
    return {
        "species": SPECIES_ART, "growth": GROWTH, "phases": [{"name": name, "from": start} for name, start in PHASES],
        "forms": [{"name": name, "from": start} for name, start in FORMS], "lineages": LINEAGES,
        "activities": ACTIVITIES, "doing": DOING, "urgeFirst": list(URGE_FIRST), "idleLoops": list(IDLE_LOOPS),
        "dreamLoops": list(DREAM_LOOPS),
    }

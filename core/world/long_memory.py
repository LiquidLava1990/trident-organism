"""Family long_memory: recall facts from dossiers shown in earlier exams (P-58). Pure: no I/O.

Each exam shows one dossier (core.exam_memory keeps the ledger in state/ and writes DOSSIER.md); a question task in a
later exam asks about dossiers it never shows again. A dossier is a topic header plus facts in prose, every name
invented from syllables seeded by a secret kept only in state/, so nothing is derivable. Features unlock by the
dossier's issue level: near-duplicate distractor names (3), aliases and attribute synonyms in a glossary (4),
explicit corrections of earlier dossiers (5), reference values naming another entity (7), silent updates (9).

Answers fold the dossiers in issue order, a later statement of an (entity, attribute) replacing the earlier one.
Question kinds: value (1), join through a reference (7), as_of a dossier (9), count over a topic (11).

FAMILY is a bare-seed probe so registry-wide consumers work; exams never issue it (ledger_only, no DROPPABLE).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from core.world.engine import FamilyDef, JsonValue, RunCases, WorldVerdict, canonical, graded, rng_for, show

NAME = "long_memory"
SYLLABLES = ("ta", "rel", "vor", "osk", "bra", "mel", "quin", "dav", "sor", "lith", "gan", "pek", "rul", "zim", "fen",
             "hob", "nar", "tib", "wex", "yol", "cad", "mur", "sel", "vik", "dro", "lam", "ber", "kos", "tun", "ilm",
             "gor", "pal", "ves", "ruk", "sim", "tor", "ulv", "bek", "cor", "dun", "eth", "fal", "hes", "jor", "kel",
             "lun", "mok", "nev")
TOPIC_NOUNS = ("register", "survey", "roll", "ledger", "manifest", "census", "inventory", "charter")
PLACES = ("Quay", "Ford", "Reach", "Moor", "Hollow", "Cross")
ALIAS_NOUNS = ("Office", "Yard", "Hall", "Gate", "House", "Works")
KIND_ATTRIBUTE, KIND_RULE, KIND_FINDING = "attribute", "rule", "finding"
TEMPLATES = {
    KIND_ATTRIBUTE: ("The {a} of {e} is {v}.", "{e} has {a} {v}.", "For {e}, the {a} stands at {v}."),
    KIND_RULE: ("Under rule {e} the {a} is {v}.", "Rule {e} sets the {a} to {v}.", "By rule {e}, {a} equals {v}."),
    KIND_FINDING: ("Survey found {a} {v} at {e}.", "At {e} the {a} was recorded as {v}.", "{e} reports {a} {v}."),
}
FEATURE_LEVELS = {"distractor": 3, "alias": 4, "correction": 5, "reference": 7, "silent": 9}
ASK_LEVELS = {"value": 1, "join": 7, "as_of": 9, "count": 11}
TOPIC_SCOPE_FROM = 7  # from this level a question's scope is a topic, below it named dossiers
TOPIC_REUSE = 0.7  # the chance a dossier continues an earlier topic, when there is one
RECENT_TOPICS = 16  # the earlier dossiers a new one may continue the topic of
MAX_FACTS, MAX_REACH = 120, 64
CAP_BASE, CAP_FACTOR = 4096, 6
EXAMPLES = 3
WORD_VALUE_SHARE = 0.25  # the share of plain values that are invented words, not integers
COUNT_SHARE = 4  # at most one hidden case in this many is a count question


@dataclass(frozen=True)
class Fact:
    entity: str
    attribute: str
    value: int | str
    label: str


@dataclass(frozen=True)
class Dossier:
    """One memo: its label (D-k), issue level, topic, facts, glossary and prose (lines is () for a ledger copy)."""

    label: str
    level: int
    topic: str
    facts: tuple[Fact, ...]
    aliases: tuple[tuple[str, str], ...] = ()  # (alias, entity)
    synonyms: tuple[tuple[str, str], ...] = ()  # (synonym, attribute)
    lines: tuple[str, ...] = ()
    features: frozenset[str] = frozenset()

    @property
    def number(self) -> int:
        return label_number(self.label)


@dataclass(frozen=True)
class MemorySpec:
    """A question: its level, the dossiers it asks about (scope) and every dossier its answers read (referenced)."""

    level: int
    scope: tuple[Dossier, ...]
    referenced: tuple[Dossier, ...]
    topic: str = ""  # the topic a topic-scope question asks about, "" for named dossiers

    def structure(self) -> int:
        """The facts the answers read."""
        return sum(len(dossier.facts) for dossier in self.referenced)


# ---------------------------------------------------------------- level table

def facts_per_dossier(level: int) -> int:
    """F(L): facts in a dossier issued at level."""
    return min(MAX_FACTS, 6 + 3 * level)


def reach(level: int) -> int:
    """R(L): how many dossiers back a question may reach."""
    return min(MAX_REACH, level + level * level // 8)


def asked(level: int) -> int:
    """A(L): named dossiers a question asks about below TOPIC_SCOPE_FROM."""
    return min(reach(level), 1 + (level - 1) // 2)


def solution_cap(compact: int) -> int:
    """The largest solution.py, in bytes, for a question whose referenced records take compact bytes."""
    return CAP_BASE + CAP_FACTOR * compact


def calls_budget(level: int) -> int:
    """S(L): the model calls of an exam after which the core takes solution.py as it stands."""
    return max(6, 30 - level)


def hidden_total(level: int) -> int:
    return min(10 + level, 30)


def label_number(label: str) -> int:
    """k of a dossier label D-k (0 for anything else)."""
    head, _, number = label.partition("-")
    return int(number) if head == "D" and number.isdigit() else 0


# ---------------------------------------------------------------- names

def _word(rng: random.Random, syllables: int) -> str:
    return "".join(rng.choice(SYLLABLES) for _ in range(syllables))


def _entity_name(rng: random.Random, kind: str) -> str:
    stem = _word(rng, 3).capitalize()
    if kind == KIND_RULE:
        return f"{stem}-{rng.randint(2, 99)}"
    return f"{stem} {rng.choice(PLACES)}" if kind == KIND_FINDING else stem


def _near_duplicate(name: str, rng: random.Random) -> str:
    """A distractor: name with one letter of its stem changed."""
    at = rng.randrange(1, min(len(name), 6))
    letters = [letter for letter in "aeioulnrst" if letter != name[at]]
    return name[:at] + rng.choice(letters) + name[at + 1:]


def _fresh(rng: random.Random, make: Callable[[random.Random], str], taken: set[str]) -> str:
    """A name make(rng) gives that is not taken yet; taken grows by it."""
    name = make(rng)
    while name in taken:
        name = make(rng)
    taken.add(name)
    return name


# ---------------------------------------------------------------- folding and resolving

def fold(dossiers: Iterable[Dossier], upto: str = "") -> dict[tuple[str, str], int | str]:
    """The latest value of every (entity, attribute) over dossiers in issue order, up to and including upto."""
    last = label_number(upto) if upto else None
    values: dict[tuple[str, str], int | str] = {}
    for dossier in sorted(dossiers, key=lambda item: item.number):
        if last is not None and dossier.number > last:
            break
        for fact in dossier.facts:
            values[(fact.entity, fact.attribute)] = fact.value
    return values


def glossary(dossiers: Iterable[Dossier]) -> tuple[dict[str, str], dict[str, str]]:
    """(alias to entity, synonym to attribute) over dossiers."""
    aliases: dict[str, str] = {}
    synonyms: dict[str, str] = {}
    for dossier in dossiers:
        aliases.update(dossier.aliases)
        synonyms.update(dossier.synonyms)
    return aliases, synonyms


def _topic_entities(dossiers: Iterable[Dossier], topic: str) -> set[str]:
    return {fact.entity for dossier in dossiers if dossier.topic == topic for fact in dossier.facts}


# ---------------------------------------------------------------- issuing a dossier

@dataclass
class _Draft:
    """A dossier being built: what it states, in order, with the line prefix of each fact."""

    rng: random.Random
    level: int
    label: str
    topic: str
    attributes: list[str]
    known: dict[tuple[str, str], tuple[int | str, str]]  # (entity, attribute) -> (value, label) on this topic
    taken: set[str]
    facts: list[tuple[Fact, str]]
    features: set[str]

    def has(self, feature: str) -> bool:
        return self.level >= FEATURE_LEVELS[feature]

    def stated(self) -> set[tuple[str, str]]:
        return {(fact.entity, fact.attribute) for fact, _ in self.facts}

    def add(self, entity: str, attribute: str, value: int | str, prefix: str = "") -> None:
        if (entity, attribute) not in self.stated():
            self.facts.append((Fact(entity, attribute, value, self.label), prefix))


def issue_dossier(secret: int, level: int, label: str, prior: Sequence[Dossier]) -> Dossier:
    """The dossier secret gives at level, labelled label, after the prior dossiers (any order). The same arguments
    always give the same dossier."""
    rng = random.Random(secret)
    draft = _draft(rng, level, label, prior)
    _restate(draft, "correction", lambda old: f"Correction to {old}: ")
    _restate(draft, "silent", lambda old: "")
    _references(draft, prior)
    _plain_facts(draft)
    aliases, synonyms = _glossary(draft, prior)
    facts = tuple(fact for fact, _ in draft.facts)
    lines = tuple(prefix + _line(rng, fact) for fact, prefix in draft.facts)
    return Dossier(label, level, draft.topic, facts, aliases, synonyms, lines, frozenset(draft.features))


def _line(rng: random.Random, fact: Fact) -> str:
    """One fact in prose, in a template of its entity's kind."""
    return rng.choice(TEMPLATES[_kind_of(fact.entity)]).format(a=fact.attribute, e=fact.entity, v=fact.value)


def restated(dossier: Dossier, secret: int) -> Dossier:
    """A ledger copy (no prose) with every stored fact stated in prose again, for a memo issued again after a reconcile
    closed it. The facts are the ones issued; only the wording (and a correction's lead-in) may differ."""
    rng = random.Random(secret)
    return Dossier(dossier.label, dossier.level, dossier.topic, dossier.facts, dossier.aliases, dossier.synonyms,
                   tuple(_line(rng, fact) for fact in dossier.facts), dossier.features)


def _draft(rng: random.Random, level: int, label: str, prior: Sequence[Dossier]) -> _Draft:
    """The topic (an earlier one, often, or a new one), its attributes and what earlier dossiers said on it."""
    recent = sorted(prior, key=lambda item: item.number)[-RECENT_TOPICS:]
    taken = {fact.entity for dossier in prior for fact in dossier.facts}
    if recent and rng.random() < TOPIC_REUSE:
        topic = rng.choice(recent).topic
    else:
        topic = f"{_word(rng, 2).capitalize()} {rng.choice(TOPIC_NOUNS)}"
    on_topic = [dossier for dossier in prior if dossier.topic == topic]
    known = {(fact.entity, fact.attribute): (fact.value, fact.label) for dossier in sorted(on_topic, key=lambda item: item.number)
             for fact in dossier.facts}
    attributes = sorted({attribute for _, attribute in known})
    while len(attributes) < 3 + level // 6:
        attributes.append(_fresh(rng, lambda r: _word(r, 2), set(attributes) | taken))
    return _Draft(rng, level, label, topic, attributes, known, taken, [], set())


def _value(rng: random.Random) -> int | str:
    return _word(rng, 3) if rng.random() < WORD_VALUE_SHARE else rng.randint(1, 999)


def _new_value(rng: random.Random, old: int | str) -> int | str:
    value = _value(rng)
    while value == old:
        value = _value(rng)
    return value


def _restate(draft: _Draft, feature: str, prefix: Callable[[str], str]) -> None:
    """Restate some facts earlier dossiers on the topic gave, with new values: corrections cite them, silent updates
    do not. Facts naming another entity keep their kind of value."""
    if not draft.has(feature) or not draft.known:
        return
    plain = sorted(key for key, (value, _) in draft.known.items() if not _is_entity(value, draft.taken))
    for key in draft.rng.sample(plain, min(len(plain), facts_per_dossier(draft.level) // 6)):
        value, old = draft.known[key]
        draft.add(key[0], key[1], _new_value(draft.rng, value), prefix(old))
        draft.features.add(feature)


def _is_entity(value: int | str, entities: set[str]) -> bool:
    return isinstance(value, str) and value in entities


def _references(draft: _Draft, prior: Sequence[Dossier]) -> None:
    """Facts whose value names another entity (a warden, a keeper), the target having facts of its own."""
    if not draft.has("reference"):
        return
    targets = sorted({entity for entity, _ in draft.known} or {fact.entity for dossier in prior for fact in dossier.facts})
    if not targets:
        return
    role = _fresh(draft.rng, lambda r: _word(r, 2), set(draft.attributes) | draft.taken)
    for _ in range(max(1, facts_per_dossier(draft.level) // 8)):
        entity = _fresh(draft.rng, lambda r: _entity_name(r, KIND_ATTRIBUTE), draft.taken)
        draft.add(entity, role, draft.rng.choice(targets))
        draft.features.add("reference")


def _plain_facts(draft: _Draft) -> None:
    """New entities, each with values for several of the topic's attributes, up to F(level) facts; from level 3 some
    are near-duplicate names of others."""
    target = facts_per_dossier(draft.level)
    names: list[str] = []
    while len(draft.facts) < target:
        kind = draft.rng.choice((KIND_ATTRIBUTE, KIND_RULE, KIND_FINDING))
        if names and draft.has("distractor") and draft.rng.random() < 0.2:
            entity = _fresh(draft.rng, lambda r: _near_duplicate(r.choice(names), r), draft.taken)
            draft.features.add("distractor")
        else:
            entity = _fresh(draft.rng, lambda r: _entity_name(r, kind), draft.taken)
        names.append(entity)
        for attribute in draft.rng.sample(draft.attributes, min(len(draft.attributes), 3)):
            if len(draft.facts) < target:
                draft.add(entity, attribute, _value(draft.rng))


def _kind_of(entity: str) -> str:
    if " " in entity:
        return KIND_FINDING
    return KIND_RULE if "-" in entity else KIND_ATTRIBUTE


def _glossary(draft: _Draft, prior: Sequence[Dossier]) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
    """From level 4: an alias for an entity of this dossier and a synonym for one of its attributes, each new."""
    if not draft.has("alias"):
        return (), ()
    used_aliases, used_synonyms = glossary(prior)
    entities = sorted({fact.entity for fact, _ in draft.facts})
    attributes = sorted({fact.attribute for fact, _ in draft.facts})
    taken = set(used_aliases) | set(used_synonyms) | draft.taken
    alias = _fresh(draft.rng, lambda r: f"the {_word(r, 2).capitalize()} {r.choice(ALIAS_NOUNS)}", taken)
    synonym = _fresh(draft.rng, lambda r: f"{_word(r, 2)} mark", taken)
    draft.features.add("alias")
    return ((alias, draft.rng.choice(entities)),), ((synonym, draft.rng.choice(attributes)),)


def render(dossier: Dossier) -> str:
    """DOSSIER.md as the organism reads it."""
    terms = [f"{entity} is also called {alias}." for alias, entity in dossier.aliases]
    terms += [f"The words {synonym} mean the {attribute}." for synonym, attribute in dossier.synonyms]
    gloss = ["## Glossary", "", *terms, ""] if terms else []
    return "\n".join([f"# Dossier {dossier.label}: {dossier.topic}", "", *gloss, "## Facts", "", *dossier.lines, ""])


# ---------------------------------------------------------------- ledger form

def dossier_record(dossier: Dossier) -> dict[str, object]:
    """The dossier as core.exam_memory keeps it in state/ (no prose)."""
    return {"label": dossier.label, "level": dossier.level, "topic": dossier.topic,
            "facts": [[fact.entity, fact.attribute, fact.value, fact.label] for fact in dossier.facts],
            "aliases": dict(dossier.aliases), "synonyms": dict(dossier.synonyms)}


def dossier_from(record: dict[str, object]) -> Dossier | None:
    """A dossier from its ledger form; None when the record holds no readable facts."""
    facts = record.get("facts")
    if not isinstance(facts, list) or not facts:
        return None
    try:
        parsed = tuple(Fact(str(entity), str(attribute), value, str(label)) for entity, attribute, value, label in facts)
    except (TypeError, ValueError):
        return None
    aliases, synonyms = record.get("aliases"), record.get("synonyms")
    return Dossier(str(record.get("label", "")), int(record.get("level", 1)), str(record.get("topic", "")), parsed,  # type: ignore[call-overload]
                   tuple(aliases.items()) if isinstance(aliases, dict) else (),
                   tuple(synonyms.items()) if isinstance(synonyms, dict) else ())


# ---------------------------------------------------------------- questions

def referenced(scope: Sequence[Dossier], kept: Sequence[Dossier]) -> tuple[Dossier, ...]:
    """The scope plus every kept dossier holding facts of an entity a scope fact names (a join target)."""
    entities = {fact.entity for dossier in kept for fact in dossier.facts}
    targets = {fact.value for dossier in scope for fact in dossier.facts if _is_entity(fact.value, entities)}
    holders = [dossier for dossier in kept if any(fact.entity in targets for fact in dossier.facts)]
    unique = {dossier.label: dossier for dossier in [*scope, *holders]}
    return tuple(sorted(unique.values(), key=lambda item: item.number))


def _targets(dossiers: Sequence[Dossier]) -> set[str]:
    entities = {fact.entity for dossier in dossiers for fact in dossier.facts}
    return {fact.value for dossier in dossiers for fact in dossier.facts if _is_entity(fact.value, entities)}  # type: ignore[misc]


def compact_bytes(dossiers: Sequence[Dossier]) -> int:
    """The size of the referenced records in canonical JSON: facts, aliases, synonyms and every join target's facts."""
    aliases, synonyms = glossary(dossiers)
    targets = _targets(dossiers)
    facts = [[fact.entity, fact.attribute, fact.value, fact.label] for dossier in dossiers for fact in dossier.facts]
    record = {"facts": facts, "aliases": aliases, "synonyms": synonyms,
              "targets": [fact for fact in facts if fact[0] in targets]}
    return len(canonical(record))  # type: ignore[arg-type]


def _unlocked(level: int, ask: str) -> bool:
    return level >= ASK_LEVELS[ask]


@dataclass(frozen=True)
class _Reading:
    """What the referenced dossiers say, folded once: latest values, glossary, attributes per entity, topic members."""

    values: dict[tuple[str, str], int | str]
    aliases: dict[str, str]
    synonyms: dict[str, str]
    owned: dict[str, list[str]]
    members: dict[str, set[str]]

    def key(self, question: dict[str, JsonValue]) -> tuple[str, str]:
        """The (entity, attribute) a question names, alias and synonym resolved."""
        entity, attribute = str(question.get("entity")), str(question.get("attribute"))
        return self.aliases.get(entity, entity), self.synonyms.get(attribute, attribute)


def _reading(dossiers: Sequence[Dossier]) -> _Reading:
    values = fold(dossiers)
    aliases, synonyms = glossary(dossiers)
    owned: dict[str, list[str]] = {}
    for entity, attribute in sorted(values):
        owned.setdefault(entity, []).append(attribute)
    members = {topic: _topic_entities(dossiers, topic) for topic in {dossier.topic for dossier in dossiers}}
    return _Reading(values, aliases, synonyms, owned, members)


def question_pool(spec: MemorySpec) -> list[JsonValue]:
    """Every question the spec can ask, in a stable order."""
    reading = _reading(spec.referenced)
    pool: list[JsonValue] = [{"ask": "value", "entity": entity, "attribute": attribute} for entity, attribute in sorted(reading.values)]
    if spec.level >= FEATURE_LEVELS["alias"]:
        pool += _glossary_questions(reading)
    if _unlocked(spec.level, "join"):
        pool += _join_questions(reading)
    if _unlocked(spec.level, "as_of"):
        pool += [{"ask": "as_of", "entity": fact.entity, "attribute": fact.attribute, "dossier": dossier.label}
                 for dossier in spec.referenced for fact in dossier.facts]
    if _unlocked(spec.level, "count"):
        pool += _count_questions(reading)
    return pool


def _glossary_questions(reading: _Reading) -> list[JsonValue]:
    pool: list[JsonValue] = [{"ask": "value", "entity": alias, "attribute": attribute}
                             for alias, entity in sorted(reading.aliases.items()) for attribute in reading.owned.get(entity, ())]
    by_attribute = {}
    for entity, attributes in reading.owned.items():
        for attribute in attributes:
            by_attribute.setdefault(attribute, []).append(entity)
    pool += [{"ask": "value", "entity": entity, "attribute": word}
             for word, attribute in sorted(reading.synonyms.items()) for entity in sorted(by_attribute.get(attribute, ()))]
    return pool


def _join_questions(reading: _Reading) -> list[JsonValue]:
    return [{"ask": "join", "entity": entity, "via": via, "attribute": attribute}
            for (entity, via), target in sorted(reading.values.items(), key=lambda item: item[0])
            if isinstance(target, str) for attribute in reading.owned.get(target, ())]


def _count_questions(reading: _Reading) -> list[JsonValue]:
    pool: list[JsonValue] = []
    attributes = sorted({attribute for _, attribute in reading.values})
    for topic, members in sorted(reading.members.items()):
        for attribute in attributes:
            numbers = sorted({value for (entity, name), value in reading.values.items()
                              if entity in members and name == attribute and isinstance(value, int)})
            pool += [{"ask": "count", "topic": topic, "attribute": attribute, "above": above} for above in numbers[1:-1:3]]
    return pool


def _answer(spec: MemorySpec, reading: _Reading, question: dict[str, JsonValue]) -> JsonValue:
    entity, attribute = reading.key(question)
    ask = question["ask"]
    if ask == "value":
        return reading.values[(entity, attribute)]
    if ask == "as_of":
        return fold(spec.referenced, str(question["dossier"]))[(entity, attribute)]
    if ask == "join":
        return reading.values[(str(reading.values[(entity, str(question["via"]))]), attribute)]
    members = reading.members.get(str(question["topic"]), set())
    return sum(1 for (owner, name), value in reading.values.items()
               if owner in members and name == attribute and isinstance(value, int) and value > int(question["above"]))  # type: ignore[call-overload]


def reference(spec: MemorySpec, x: JsonValue) -> JsonValue:
    """The answer to question x from the referenced dossiers. A question about anything they do not hold raises."""
    return _answer(spec, _reading(spec.referenced), x)  # type: ignore[arg-type]


def _keys(reading: _Reading, question: dict[str, JsonValue]) -> set[tuple[str, str]]:
    entity, attribute = reading.key(question)
    if question["ask"] == "join":
        via = str(question["via"])
        return {(entity, via), (str(reading.values.get((entity, via))), attribute)}
    if question["ask"] == "count":
        members = reading.members.get(str(question["topic"]), set())
        return {key for key in reading.values if key[0] in members and key[1] == attribute}
    return {(entity, attribute)}


def keys_of(spec: MemorySpec, x: JsonValue) -> set[tuple[str, str]]:
    """The (entity, attribute) facts question x reads."""
    return _keys(_reading(spec.referenced), x)  # type: ignore[arg-type]


def shown_examples(spec: MemorySpec, secret: int) -> list[JsonValue]:
    """The EXAMPLES worked examples a question shows: plain value questions drawn by the question's secret."""
    plain = [{"ask": "value", "entity": entity, "attribute": attribute} for entity, attribute in sorted(fold(spec.referenced))]
    return random.Random(secret).sample(plain, min(EXAMPLES, len(plain)))  # type: ignore[arg-type]


def hidden_inputs(spec: MemorySpec, secret: int, nonce: int, shown: Sequence[JsonValue]) -> list[JsonValue]:
    """Hidden questions for one grading: drawn from the referenced set by (secret, nonce), none reading a fact a shown
    example reads, at most one in COUNT_SHARE a count."""
    reading = _reading(spec.referenced)
    used = set().union(*(_keys(reading, x) for x in shown)) if shown else set()  # type: ignore[arg-type]
    pool = [x for x in question_pool(spec) if not _keys(reading, x) & used]  # type: ignore[arg-type]
    rng = rng_for(NAME, secret, "hidden", nonce)
    rng.shuffle(pool)
    count = min(hidden_total(spec.level), len(pool))
    counts = [x for x in pool if x["ask"] == "count"][: count // COUNT_SHARE]  # type: ignore[index]
    others = [x for x in pool if x["ask"] != "count"]  # type: ignore[index]
    return (counts + others)[:count]


def verify(spec: MemorySpec, run_cases: RunCases, secret: int, nonce: int) -> WorldVerdict:
    """Grade a solution on the hidden questions of (secret, nonce), with the constant baseline."""
    reading = _reading(spec.referenced)
    cases = [(x, _answer(spec, reading, x)) for x in hidden_inputs(spec, secret, nonce, shown_examples(spec, secret))]  # type: ignore[arg-type]
    return graded(FAMILY, spec, cases, run_cases)  # type: ignore[arg-type]


def _scope_text(spec: MemorySpec) -> str:
    if spec.topic:
        return (f"Every dossier on the topic {spec.topic} you were shown among the last {reach(spec.level)} dossiers, "
                "and any dossier holding facts of an entity they name.")
    labels = ", ".join(dossier.label for dossier in spec.scope)
    return f"The dossiers {labels}, and any dossier holding facts of an entity they name."


def _kinds_text(level: int) -> list[str]:
    kinds = ['- `{"ask": "value", "entity": E, "attribute": A}`: the latest value of A for E (E may be an alias and A a '
             'synonym from a glossary).']
    if _unlocked(level, "join"):
        kinds.append('- `{"ask": "join", "entity": E, "via": V, "attribute": A}`: A of the entity named by the V of E.')
    if _unlocked(level, "as_of"):
        kinds.append('- `{"ask": "as_of", "entity": E, "attribute": A, "dossier": "D-k"}`: the value of A for E as it '
                     'stood once dossier D-k was issued.')
    if _unlocked(level, "count"):
        kinds.append('- `{"ask": "count", "topic": T, "attribute": A, "above": N}`: how many entities on topic T have a '
                     'latest integer A above N.')
    return kinds


def question_statement(spec: MemorySpec, task_id: str, examples: Sequence[JsonValue], cap: int, calls: int) -> str:
    """The TASK.md of a question: scope, kinds, the size cap and the call budget, and the worked examples only."""
    blocks = [f"Example {index}\n\nInput `x`:\n```json\n{show(x)}\n```\nReturn value:\n```json\n{show(reference(spec, x))}\n```"
              for index, x in enumerate(examples, start=1)]
    return "\n".join([
        f"# World task: Recall stored dossiers (level {spec.level})", "", f"Task id: `{task_id}`", "",
        "## What to deliver", "",
        "Write `solution.py` next to this file. It must define `solve(x)` and answer from what it holds itself: it runs "
        "alone in an empty folder, with nothing else of your body there, and may not read files or use the network. "
        "Use the Python standard library only.", "",
        f"The core takes solution.py as it stands after the {calls}th model call of this exam, counting your lanes and "
        "every wake this exam stays open in (or at its close if sooner). Write it first.", "",
        f"Size cap: solution.py may be at most {cap} bytes; a larger one is graded as no solution.", "",
        f"Grading: up to {hidden_total(spec.level)} hidden questions, freshly drawn for every verification, none about a fact "
        f"an example below shows. All share a time limit of {FAMILY.time_limit(spec.level):g} seconds. Every answer must "
        "be exactly right; integers are JSON integers.", "",
        "## Specification", "",
        f"Answers come from these dossiers only, shown in earlier exams and never shown again: {_scope_text(spec)} A later "
        "statement of a fact replaces an earlier one, whether it says so or not.", "",
        "Questions are JSON objects of these kinds:", "", *_kinds_text(spec.level), "",
        "## Worked examples", "", "\n\n".join(blocks), ""])


# ---------------------------------------------------------------- the bare-seed probe (never issued)

def _probe_dossiers(level: int) -> int:
    return asked(level) if level < TOPIC_SCOPE_FROM else min(reach(level), 3)


def build_spec(rng: random.Random, level: int) -> MemorySpec:
    """A probe question over dossiers made from rng, for registry-wide consumers; an exam never issues it."""
    dossiers: list[Dossier] = []
    for number in range(1, _probe_dossiers(level) + 1):
        dossiers.append(issue_dossier(rng.getrandbits(64), level, f"D-{number}", dossiers))
    return MemorySpec(level, tuple(dossiers), tuple(dossiers))


def describe(spec: MemorySpec) -> str:
    """The probe's statement: its dossiers, then the question kinds."""
    issued = "\n".join(render(dossier) for dossier in spec.referenced)
    return "\n".join([issued, "Answer questions about the dossiers above. Questions are JSON objects of these kinds:", "",
                      *_kinds_text(spec.level)])


def make_input(spec: MemorySpec, rng: random.Random) -> JsonValue:
    return rng.choice(question_pool(spec))


def difficulty(spec: MemorySpec) -> float:
    return float(spec.structure() + sum(_unlocked(spec.level, ask) for ask in ASK_LEVELS))


def probe_hidden_count(level: int) -> int:
    """Fewer hidden cases than the probe's questions, so two nonces draw different sets."""
    return max(2, min(hidden_total(level), facts_per_dossier(level) // 4))


FAMILY: FamilyDef[MemorySpec] = FamilyDef(
    name=NAME,
    title="Recall stored dossiers",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    hidden_count=probe_hidden_count,
    joined_late=True,
    ledger_only=True,
)

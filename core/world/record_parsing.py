"""Family record_parsing: parse records written in a grammar invented per seed.

Per seed: positional or keyed layout, the record, field and key separators,
field names, types and defaults, and which grammar features are on (quoting
with one of two escape styles, comments, whitespace trimming, digit
underscores, hex integers, plus signs, a null word, booleans, integer lists,
unknown keys, duplicate keys with first-wins or last-wins). Level: one more
grammar feature per level until all are on, one more field per level to level
14 and then one per three levels, more records per input.
"""

from __future__ import annotations

import random
import string
from dataclasses import dataclass, field

from core.world.engine import PROBED_TO, FamilyDef, JsonValue, show

REC_SEPS = ("\n", ";", "~")
FIELD_SEPS = (",", "|", "\t", "^", "/")
KV_SEPS = ("=", ":", "=>", "@")
SUB_SEPS = ("+", "&", "*")
QUOTES = ('"', "'", "`")
COMMENTS = ("#", "%", "!")
BOOL_WORDS = (("yes", "no"), ("on", "off"), ("Y", "N"), ("true", "false"), ("T", "F"))
COMMON = ("quote", "comment", "trim", "underscore", "hex", "bool", "list", "plus", "null")
KEYED_ONLY = ("unknown", "dup")
NULL_WORDS = ("<nil>", "(null)", "[none]")  # no separator, quote or comment character in any of them
SYLLABLES = ("ka", "lo", "mi", "ru", "te", "zo", "pa", "ni", "vu", "se", "do", "ga")
MAX_GROWTH = 14  # records stop growing here; fields grow slowly beyond it
SEP_NAMES = {"\n": "newline (\\n)", "\t": "tab (\\t)", " ": "space"}


@dataclass(frozen=True)
class FieldDef:
    name: str
    kind: str  # int | str | bool | list
    default: JsonValue


@dataclass(frozen=True)
class ParseSpec:
    level: int
    keyed: bool
    rec_sep: str
    field_sep: str
    kv_sep: str
    sub_sep: str
    quote: str
    backslash: bool
    comment: str
    features: frozenset[str]
    bool_words: tuple[str, str]
    first_wins: bool
    fields: tuple[FieldDef, ...]
    max_records: int
    null_word: str


@dataclass
class _Acc:
    """Characters of the field being scanned, each flagged quoted or not."""

    chars: list[tuple[str, bool]] = field(default_factory=list)
    key: list[tuple[str, bool]] | None = None


def _name(rng: random.Random, used: set[str]) -> str:
    while True:
        name = "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 3)))
        if name not in used:
            used.add(name)
            return name


def _default_for(kind: str, rng: random.Random) -> JsonValue:
    if kind == "int":
        return rng.randint(-9, 99)
    if kind == "bool":
        return rng.random() < 0.5
    if kind == "list":
        return []
    return rng.choice(("none", "n/a", "unknown", "?"))


def field_count(level: int) -> int:
    return 2 + min(level, MAX_GROWTH) + max(0, level - MAX_GROWTH) // 3


def _fields(rng: random.Random, level: int, features: frozenset[str]) -> tuple[FieldDef, ...]:
    kinds = ["int", "str"]
    kinds += ["bool"] if "bool" in features else []
    kinds += ["list"] if "list" in features else []
    used: set[str] = set()
    picked = list(kinds) + [rng.choice(kinds) for _ in range(max(0, field_count(level) - len(kinds)))]
    rng.shuffle(picked)
    return tuple(FieldDef(_name(rng, used), k, _default_for(k, rng)) for k in picked)


def build_spec(rng: random.Random, level: int) -> ParseSpec:
    keyed = rng.random() < 0.5
    pool = list(COMMON) + (list(KEYED_ONLY) if keyed else [])
    features = frozenset(rng.sample(pool, min(len(COMMON), level)))  # same count for both layouts
    words = rng.choice(BOOL_WORDS)
    return ParseSpec(
        level=level, keyed=keyed, rec_sep=rng.choice(REC_SEPS), field_sep=rng.choice(FIELD_SEPS),
        kv_sep=rng.choice(KV_SEPS), sub_sep=rng.choice([s for s in SUB_SEPS if s != "+" or "plus" not in features]),
        quote=rng.choice(QUOTES),
        backslash=rng.random() < 0.5, comment=rng.choice(COMMENTS), features=features,
        bool_words=words, first_wins=rng.random() < 0.5,
        fields=_fields(rng, level, features), max_records=2 + min(level, MAX_GROWTH),
        null_word=rng.choice(NULL_WORDS),
    )


# ---------------------------------------------------------------- parsing (reference)

def _read_quoted(spec: ParseSpec, text: str, i: int, acc: list[tuple[str, bool]]) -> int:
    """Consume a quoted section starting after the opening quote; return the next index."""
    while i < len(text):
        ch = text[i]
        if spec.backslash and ch == "\\" and i + 1 < len(text):
            acc.append((text[i + 1], True))
            i += 2
            continue
        if ch == spec.quote:
            if not spec.backslash and text[i + 1:i + 2] == spec.quote:
                acc.append((ch, True))
                i += 2
                continue
            return i + 1
        acc.append((ch, True))
        i += 1
    return i


def _scan(spec: ParseSpec, text: str) -> list[list[_Acc]]:
    records: list[list[_Acc]] = []
    fields: list[_Acc] = []
    acc = _Acc()
    i = 0
    while i < len(text):
        at_start = not fields and not acc.chars and acc.key is None
        if "comment" in spec.features and at_start and text[i] == spec.comment:
            end = text.find(spec.rec_sep, i)
            i = len(text) if end < 0 else end
            continue
        if "quote" in spec.features and text[i] == spec.quote:
            i = _read_quoted(spec, text, i + 1, acc.chars)
        elif text.startswith(spec.rec_sep, i):
            records.append(fields + [acc])
            fields, acc = [], _Acc()
            i += len(spec.rec_sep)
        elif text.startswith(spec.field_sep, i):
            fields.append(acc)
            acc = _Acc()
            i += len(spec.field_sep)
        elif spec.keyed and acc.key is None and text.startswith(spec.kv_sep, i):
            acc.key, acc.chars = acc.chars, []
            i += len(spec.kv_sep)
        else:
            acc.chars.append((text[i], False))
            i += 1
    records.append(fields + [acc])
    return [r for r in records if not (len(r) == 1 and not r[0].chars and r[0].key is None)]


def _clean(spec: ParseSpec, chars: list[tuple[str, bool]]) -> str:
    start, end = 0, len(chars)
    if "trim" in spec.features:
        while start < end and chars[start] == (" ", False):
            start += 1
        while end > start and chars[end - 1] == (" ", False):
            end -= 1
    return "".join(ch for ch, _ in chars[start:end])


def _value_text(spec: ParseSpec, chars: list[tuple[str, bool]]) -> str:
    """The cleaned value; the unquoted null word reads as empty, so the field takes its default."""
    text = _clean(spec, chars)
    is_null = "null" in spec.features and text == spec.null_word and not any(quoted for _, quoted in chars)
    return "" if is_null else text


def _to_int(spec: ParseSpec, raw: str) -> int:
    text = raw.replace("_", "") if "underscore" in spec.features else raw
    sign = -1 if text.startswith("-") else 1
    signed = text[:1] == "-" or ("plus" in spec.features and text[:1] == "+")
    body = text[1:] if signed else text
    if "hex" in spec.features and body.lower().startswith("0x"):
        return sign * int(body[2:], 16)
    return sign * int(body)


def _convert(spec: ParseSpec, fdef: FieldDef, raw: str) -> JsonValue:
    if raw == "":
        return fdef.default
    if fdef.kind == "int":
        return _to_int(spec, raw)
    if fdef.kind == "bool":
        return raw == spec.bool_words[0]
    if fdef.kind == "list":
        return [_to_int(spec, part) for part in raw.split(spec.sub_sep)]
    return raw


def _raw_values(spec: ParseSpec, record: list[_Acc]) -> dict[str, str]:
    if not spec.keyed:
        names = [f.name for f in spec.fields]
        return {names[i]: _value_text(spec, acc.chars) for i, acc in enumerate(record[: len(names)])}
    values: dict[str, str] = {}
    for acc in record:
        key = _clean(spec, acc.key or [])
        if key in values and spec.first_wins:
            continue
        values[key] = _value_text(spec, acc.chars)
    return values


def reference(spec: ParseSpec, x: JsonValue) -> JsonValue:
    out: list[JsonValue] = []
    for record in _scan(spec, str(x)):
        raw = _raw_values(spec, record)
        out.append({f.name: _convert(spec, f, raw.get(f.name, "")) for f in spec.fields})
    return out


# ---------------------------------------------------------------- generation

def _int_text(spec: ParseSpec, rng: random.Random, value: int) -> str:
    sign = "-" if value < 0 else ("+" if "plus" in spec.features and rng.random() < 0.4 else "")
    if "hex" in spec.features and rng.random() < 0.4:
        digits = format(abs(value), "x")
        return sign + "0x" + (digits.upper() if rng.random() < 0.3 else digits)
    digits = str(abs(value))
    if "underscore" in spec.features and len(digits) > 3 and rng.random() < 0.6:
        digits = f"{abs(value):_}"
    return sign + digits


def _quote(spec: ParseSpec, text: str) -> str:
    if spec.backslash:
        body = text.replace("\\", "\\\\").replace(spec.quote, "\\" + spec.quote)
    else:
        body = text.replace(spec.quote, spec.quote * 2)
    return spec.quote + body + spec.quote


def _str_value(spec: ParseSpec, rng: random.Random) -> tuple[str, str]:
    words = ["".join(rng.choice(string.ascii_letters + string.digits) for _ in range(rng.randint(1, 5)))
             for _ in range(rng.randint(1, 3))]
    value = " ".join(words)
    if "quote" not in spec.features:
        return value, value
    if rng.random() < 0.5:
        specials = [spec.field_sep, spec.rec_sep, spec.quote, " ", spec.kv_sep, "\\"]
        value = value + rng.choice(specials) + words[0]
        if rng.random() < 0.3:
            value = " " + value
        return value, _quote(spec, value)
    return value, (_quote(spec, value) if rng.random() < 0.3 else value)


def _value(spec: ParseSpec, rng: random.Random, fdef: FieldDef) -> tuple[JsonValue, str]:
    scale = 10 ** (1 + spec.level // 2)
    if fdef.kind == "int":
        value = rng.randint(-scale, scale * 50)
        return value, _int_text(spec, rng, value)
    if fdef.kind == "bool":
        flag = rng.random() < 0.5
        return flag, spec.bool_words[0 if flag else 1]
    if fdef.kind == "list":
        items = [rng.randint(-scale, scale) for _ in range(rng.randint(1, 4))]
        return items, spec.sub_sep.join(_int_text(spec, rng, v) for v in items)
    return _str_value(spec, rng)


def _pad(spec: ParseSpec, rng: random.Random, text: str) -> str:
    if "trim" not in spec.features:
        return text
    return " " * rng.randint(0, 2) + text + " " * rng.randint(0, 2)


def _positional(spec: ParseSpec, rng: random.Random, values: list[tuple[JsonValue, str] | None]) -> str:
    texts = ["" if v is None else _pad(spec, rng, v[1]) for v in values]
    while texts and values[-1] is None and rng.random() < 0.7:
        texts.pop()
        values = values[:-1]
    return spec.field_sep.join(texts) if texts else spec.field_sep


def _keyed(spec: ParseSpec, rng: random.Random, values: list[tuple[JsonValue, str] | None]) -> str:
    parts: list[str] = []
    for fdef, val in zip(spec.fields, values, strict=True):
        if val is None:
            continue
        parts.append(_pad(spec, rng, fdef.name) + spec.kv_sep + _pad(spec, rng, val[1]))
    rng.shuffle(parts)
    used = {f.name for f in spec.fields}
    if "unknown" in spec.features and rng.random() < 0.6:
        parts.insert(rng.randint(0, len(parts)), _name(rng, used) + spec.kv_sep + "x1")
    if "dup" in spec.features and values[0] is not None and rng.random() < 0.7:
        _add_duplicate(spec, rng, parts)
    return spec.field_sep.join(parts) if parts else spec.fields[0].name + spec.kv_sep


def _add_duplicate(spec: ParseSpec, rng: random.Random, parts: list[str]) -> None:
    """Insert a decoy copy of the first field where the duplicate rule makes it lose."""
    first = spec.fields[0]
    prefix = first.name + spec.kv_sep
    index = next((i for i, p in enumerate(parts) if p.lstrip(" ").startswith(prefix)), None)
    if index is None:
        return
    decoy = prefix + _value(spec, rng, first)[1]
    parts.insert(index + 1 if spec.first_wins else index, decoy)


def _record(spec: ParseSpec, rng: random.Random) -> tuple[str, dict[str, JsonValue]]:
    values: list[tuple[JsonValue, str] | None] = []
    for fdef in spec.fields:
        if "null" in spec.features and rng.random() < 0.12:
            values.append((fdef.default, spec.null_word))
            continue
        values.append(None if rng.random() < 0.2 else _value(spec, rng, fdef))
    expected = {f.name: (f.default if v is None else v[0]) for f, v in zip(spec.fields, values, strict=True)}
    text = (_keyed if spec.keyed else _positional)(spec, rng, values)
    return text, expected


def generate_records(spec: ParseSpec, rng: random.Random) -> tuple[str, list[JsonValue]]:
    """The input text plus the records it was built from (an independent oracle)."""
    lines: list[str] = []
    expected: list[JsonValue] = []
    for _ in range(rng.randint(1, spec.max_records)):
        if "comment" in spec.features and rng.random() < 0.3:
            lines.append(spec.comment + " note " + spec.field_sep + " skip")
        text, record = _record(spec, rng)
        lines.append(text)
        expected.append(record)
    tail = spec.rec_sep if rng.random() < 0.3 else ""
    return spec.rec_sep.join(lines) + tail, expected


def make_input(spec: ParseSpec, rng: random.Random) -> JsonValue:
    return generate_records(spec, rng)[0]


# ---------------------------------------------------------------- statement

def _sep(text: str) -> str:
    return SEP_NAMES.get(text, f"`{text}`")


def _layout_rules(spec: ParseSpec) -> list[str]:
    if not spec.keyed:
        cols = ", ".join(f"`{f.name}`" for f in spec.fields)
        return [
            f"- Layout: positional. The fields of a record are, in order: {cols}. "
            "Trailing fields may be missing entirely.",
        ]
    rules = [
        f"- Layout: keyed. Each field is `key{spec.kv_sep}value`, split at the first {_sep(spec.kv_sep)} "
        "that is not inside quotes. Fields may come in any order and may be missing.",
    ]
    if "unknown" in spec.features:
        rules.append("- Fields whose key is not one of the listed names are ignored.")
    if "dup" in spec.features:
        which = "first" if spec.first_wins else "last"
        rules.append(f"- If a key occurs more than once in a record, the {which} occurrence counts.")
    return rules


def _quote_rules(spec: ParseSpec) -> list[str]:
    if "quote" not in spec.features:
        return ["- There is no quoting: values never contain a separator."]
    escape = (
        f"Inside quotes a backslash makes the next character literal (so `\\{spec.quote}` is a quote "
        "and `\\` is a backslash)."
        if spec.backslash
        else f"Inside quotes a doubled quote `{spec.quote}{spec.quote}` stands for one quote character; "
        "a backslash is an ordinary character."
    )
    return [
        f"- Quoting: the character {_sep(spec.quote)} opens a quoted section that ends at the next "
        "unescaped quote. Inside it every character, including any separator, is literal text. "
        + escape + " The quote characters themselves are not part of the value.",
    ]


def _type_rules(spec: ParseSpec) -> list[str]:
    sign = "an optional leading `-` or `+`" if "plus" in spec.features else "an optional leading `-`"
    ints = f"{sign} then decimal digits"
    if "underscore" in spec.features:
        ints += "; underscores `_` may appear between digits and are ignored"
    if "hex" in spec.features:
        ints += "; after the optional sign, a `0x` prefix means the digits are hexadecimal (either case)"
    rules = [f"- `int`: {ints}. Return a JSON integer.", "- `str`: the text itself, returned as a JSON string."]
    if "bool" in spec.features:
        rules.append(f"- `bool`: `{spec.bool_words[0]}` is true and `{spec.bool_words[1]}` is false.")
    if "list" in spec.features:
        rules.append(f"- `list`: integers (written like `int`) separated by {_sep(spec.sub_sep)}; "
                     "return a JSON list of integers.")
    return rules


def describe(spec: ParseSpec) -> str:
    lines = [
        "`x` is a string holding zero or more records. Parse it and return a JSON list with one "
        "object per record, in input order. Each object has exactly the keys listed in the field "
        "table, with values converted to the field's type.",
        "",
        "Grammar:",
        f"- Records are separated by {_sep(spec.rec_sep)}. An empty record (nothing at all between "
        "two record separators, or before the first, or after the last) is skipped.",
    ]
    if "comment" in spec.features:
        lines.append(f"- A record whose very first character is {_sep(spec.comment)} is a comment and is "
                     "skipped. Comments contain no quote characters and no record separator.")
    lines.append(f"- Fields inside a record are separated by {_sep(spec.field_sep)}.")
    lines += _layout_rules(spec) + _quote_rules(spec)
    if "trim" in spec.features:
        lines.append("- Spaces (only the space character) at the start and end of every key and value "
                     "are removed, except spaces inside quotes.")
    else:
        lines.append("- Spaces are significant and never removed.")
    if "null" in spec.features:
        lines.append(f"- A value that is exactly `{spec.null_word}` (after trimming, if any) and contains no quoted "
                     "part counts as empty.")
    lines.append("- A field whose value is empty (after the rules above), or that is missing, takes "
                 "its default.")
    lines += ["", "Types:"] + _type_rules(spec) + ["", "Fields (name, type, default):"]
    lines += [f"- `{f.name}`: {f.kind}, default `{show(f.default)}`" for f in spec.fields]
    return "\n".join(lines)


def difficulty(spec: ParseSpec) -> float:
    return 2.0 * len(spec.features) + len(spec.fields) + spec.max_records / 2


FAMILY: FamilyDef[ParseSpec] = FamilyDef(
    name="record_parsing",
    title="Record parsing from a random grammar",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)

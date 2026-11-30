"""Family codec: implement both directions of a reversible encoding invented per seed.

Per seed: which steps the encoder has (run-length coding in one of two
layouts, an affine letter cipher, reversal, block reversal, pair swapping,
interleaving, a digit shift, XOR with a key written as hex, a checksum), their
parameters and order. Level: more steps (1 + level), checksum corruption that
decode must reject, longer messages.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from typing import Callable

from core.world.engine import PROBED_TO, FamilyDef, JsonValue

AFFINE_A = (3, 5, 7, 9, 11, 15, 17, 19, 21, 23, 25)
MOVABLE = ("affine", "reverse", "blocks", "swap", "interleave", "digits", "xor")
SEPARATORS = ("-", "#", ".", "!")
CHECK_MOD = 97


class CodecFault(Exception):
    """A decode input that fails its checksum."""


@dataclass(frozen=True)
class CodecSpec:
    level: int
    steps: tuple[tuple[str, tuple[int, ...]], ...]
    rle_count_first: bool
    checksum_sep: str
    corrupt: bool
    max_len: int


def _params(rng: random.Random, kind: str) -> tuple[int, ...]:
    if kind == "affine":
        return rng.choice(AFFINE_A), rng.randint(1, 25)
    if kind == "blocks":
        return (rng.randint(2, 5),)
    if kind == "digits":
        return (rng.randint(1, 9),)
    if kind == "xor":
        return tuple(rng.randint(1, 120) for _ in range(rng.randint(2, 4)))
    return ()


def build_spec(rng: random.Random, level: int) -> CodecSpec:
    """Redraw until every step changes the encoding of typical texts."""
    spec = _draw_spec(rng, level)
    for _ in range(80):
        if _every_step_matters(spec):
            return spec
        spec = _draw_spec(rng, level)
    return spec


def _every_step_matters(spec: CodecSpec) -> bool:
    probe = random.Random(spec.level)
    plains = [_plain(spec, probe) for _ in range(8)]
    full = [encode(spec, text) for text in plains]
    for i in range(len(spec.steps)):
        reduced = replace(spec, steps=spec.steps[:i] + spec.steps[i + 1:])
        if all(encode(reduced, text) == out for text, out in zip(plains, full, strict=True)):
            return False
    return True


def _draw_spec(rng: random.Random, level: int) -> CodecSpec:
    count = 1 + level
    kinds: list[str] = []
    if rng.random() < 0.5:
        kinds.append("rle")
    pool = list(MOVABLE)
    while len(kinds) < count:
        if not pool:
            pool = [k for k in MOVABLE if k != "xor"]  # one XOR at most: each doubles the length
        kinds.append(pool.pop(rng.randrange(len(pool))))
    if level >= 3 and rng.random() < 0.7:
        kinds.append("checksum")
    steps = tuple((k, _params(rng, k)) for k in kinds)
    return CodecSpec(level, steps, rng.random() < 0.5, rng.choice(SEPARATORS), level >= 4, 6 + 2 * min(level, 20))


# ---------------------------------------------------------------- the steps

def _affine(s: str, a: int, b: int) -> str:
    return "".join(chr((a * (ord(c) - 97) + b) % 26 + 97) if "a" <= c <= "z" else c for c in s)


def _unaffine(s: str, a: int, b: int) -> str:
    inv = pow(a, -1, 26)
    return "".join(chr(inv * (ord(c) - 97 - b) % 26 + 97) if "a" <= c <= "z" else c for c in s)


def _blocks(s: str, k: int) -> str:
    return "".join(s[i:i + k][::-1] for i in range(0, len(s), k))


def _swap(s: str) -> str:
    chars = list(s)
    for i in range(0, len(chars) - 1, 2):
        chars[i], chars[i + 1] = chars[i + 1], chars[i]
    return "".join(chars)


def _uninterleave(s: str) -> str:
    half = (len(s) + 1) // 2
    out = [""] * len(s)
    out[0::2], out[1::2] = list(s[:half]), list(s[half:])
    return "".join(out)


def _xor(s: str, key: tuple[int, ...]) -> str:
    return "".join(format(ord(c) ^ key[i % len(key)], "02x") for i, c in enumerate(s))


def _unxor(s: str, key: tuple[int, ...]) -> str:
    return "".join(chr(int(s[2 * i:2 * i + 2], 16) ^ key[i % len(key)]) for i in range(len(s) // 2))


def _shift_digits(s: str, k: int) -> str:
    return "".join(str((int(c) + k) % 10) if c.isdigit() else c for c in s)


def _rle(s: str, count_first: bool) -> str:
    out: list[str] = []
    i = 0
    while i < len(s):
        j = i
        while j < len(s) and s[j] == s[i]:
            j += 1
        out.append(f"{j - i}{s[i]}" if count_first else f"{s[i]}{j - i}")
        i = j
    return "".join(out)


def _unrle(s: str, count_first: bool) -> str:
    out: list[str] = []
    i = 0
    while i < len(s):
        if count_first:
            j = i
            while s[j].isdigit():
                j += 1
            out.append(s[j] * int(s[i:j]))
            i = j + 1
        else:
            j = i + 1
            while j < len(s) and s[j].isdigit():
                j += 1
            out.append(s[i] * int(s[i + 1:j]))
            i = j
    return "".join(out)


def _checksum(s: str) -> int:
    return sum(ord(c) for c in s) % CHECK_MOD


def _add_checksum(spec: CodecSpec, p: tuple[int, ...], s: str) -> str:
    return f"{s}{spec.checksum_sep}{_checksum(s)}"


def _strip_checksum(spec: CodecSpec, p: tuple[int, ...], s: str) -> str:
    body, _, check = s.rpartition(spec.checksum_sep)
    if not check.isdigit() or int(check) != _checksum(body):
        raise CodecFault("checksum mismatch")
    return body


type Coder = Callable[[CodecSpec, tuple[int, ...], str], str]

# kind -> (encode one step, decode one step)
CODERS: dict[str, tuple[Coder, Coder]] = {
    "rle": (lambda c, p, s: _rle(s, c.rle_count_first), lambda c, p, s: _unrle(s, c.rle_count_first)),
    "affine": (lambda c, p, s: _affine(s, p[0], p[1]), lambda c, p, s: _unaffine(s, p[0], p[1])),
    "reverse": (lambda c, p, s: s[::-1], lambda c, p, s: s[::-1]),
    "blocks": (lambda c, p, s: _blocks(s, p[0]), lambda c, p, s: _blocks(s, p[0])),
    "swap": (lambda c, p, s: _swap(s), lambda c, p, s: _swap(s)),
    "interleave": (lambda c, p, s: s[0::2] + s[1::2], lambda c, p, s: _uninterleave(s)),
    "digits": (lambda c, p, s: _shift_digits(s, p[0]), lambda c, p, s: _shift_digits(s, 10 - p[0])),
    "xor": (lambda c, p, s: _xor(s, p), lambda c, p, s: _unxor(s, p)),
    "checksum": (_add_checksum, _strip_checksum),
}


def encode(spec: CodecSpec, text: str) -> str:
    for kind, params in spec.steps:
        text = CODERS[kind][0](spec, params, text)
    return text


def decode(spec: CodecSpec, text: str) -> str | None:
    try:
        for kind, params in reversed(spec.steps):
            text = CODERS[kind][1](spec, params, text)
    except CodecFault:
        return None
    return text


def reference(spec: CodecSpec, x: JsonValue) -> JsonValue:
    request = x if isinstance(x, dict) else {}
    data = str(request.get("data", ""))
    return encode(spec, data) if request.get("op") == "encode" else decode(spec, data)


# ---------------------------------------------------------------- generation

def _plain(spec: CodecSpec, rng: random.Random) -> str:
    out: list[str] = []
    target = rng.randint(spec.max_len // 2, spec.max_len)
    while len(out) < target:
        ch = rng.choice("abcdefghijklmnopqrstuvwxyz ")
        out.extend(ch * (rng.randint(2, 12) if rng.random() < 0.2 else 1))
    return "".join(out)


def _corrupted(spec: CodecSpec, rng: random.Random, encoded: str) -> str:
    body, sep, check = encoded.rpartition(spec.checksum_sep)
    i = rng.randrange(len(body))
    swapped = "z" if body[i] != "z" else "y"
    return body[:i] + swapped + body[i + 1:] + sep + check


def make_input(spec: CodecSpec, rng: random.Random) -> JsonValue:
    plain = _plain(spec, rng)
    if rng.random() < 0.5:
        return {"op": "encode", "data": plain}
    encoded = encode(spec, plain)
    has_check = any(kind == "checksum" for kind, _ in spec.steps)
    if has_check and spec.corrupt and rng.random() < 0.25:
        encoded = _corrupted(spec, rng, encoded)
    return {"op": "decode", "data": encoded}


# ---------------------------------------------------------------- statement

def _step_text(spec: CodecSpec, kind: str, p: tuple[int, ...]) -> str:
    if kind == "rle":
        layout = "the run length in decimal, then the character" if spec.rle_count_first else (
            "the character, then the run length in decimal")
        return f"Run-length code: replace every maximal run of one repeated character by {layout} (runs of length 1 too)."
    texts = {
        "affine": lambda: f"Affine cipher: replace each lower-case letter with index i (a=0 .. z=25) by the letter "
                          f"with index ({p[0]} * i + {p[1]}) mod 26. Other characters stay.",
        "reverse": lambda: "Reverse the whole string.",
        "blocks": lambda: f"Cut the string into consecutive blocks of {p[0]} characters (the last may be "
                          "shorter) and reverse each block in place.",
        "swap": lambda: "Swap the characters at positions 0 and 1, 2 and 3, and so on (a final unpaired one stays).",
        "interleave": lambda: "Write the characters at even positions (0, 2, 4, ...) followed by those at odd positions.",
        "digits": lambda: f"Replace every digit d by (d + {p[0]}) mod 10.",
        "xor": lambda: f"XOR: with key bytes {list(p)}, replace the character at position i by the two-digit "
                       "lower-case hex form of (its code XOR key[i mod key length]).",
        "checksum": lambda: f"Append `{spec.checksum_sep}` and then, in decimal, the sum of the character codes of the "
                            f"string so far, mod {CHECK_MOD}.",
    }
    return texts[kind]()


def describe(spec: CodecSpec) -> str:
    steps = [f"{i}. {_step_text(spec, k, p)}" for i, (k, p) in enumerate(spec.steps, start=1)]
    has_check = any(kind == "checksum" for kind, _ in spec.steps)
    corrupt = (" A decode input may have been damaged after encoding (one character of the part before the last "
               f"`{spec.checksum_sep}` changed); if its checksum does not match, return null.") if (
        has_check and spec.corrupt) else ""
    return "\n".join([
        "`x` is `{\"op\": \"encode\" | \"decode\", \"data\": string}`. Plain texts consist of lower-case letters and "
        f"spaces (length at most {spec.max_len + 11}). The encoder applies these steps in order:",
        "",
        *steps,
        "",
        "For `encode`, return the encoded string. For `decode`, `data` is an encoder output; return the plain text "
        f"it came from (decoding undoes the steps in reverse order).{corrupt} Return a JSON string (or null as stated).",
    ])


def difficulty(spec: CodecSpec) -> float:
    return 2.0 * len(spec.steps) + (2 if spec.corrupt else 0) + spec.max_len / 8


FAMILY: FamilyDef[CodecSpec] = FamilyDef(
    name="codec",
    title="Random codec, both directions",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)

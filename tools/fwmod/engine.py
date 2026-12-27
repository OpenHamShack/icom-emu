"""Radio-neutral, atomic recipe engine. Codec and release tables own all radio facts."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from .codec import Image
from .radios import get_codec
from .errors import RecipeError
from .tables import (PROFILES, Identity, Region, Profile, load_profile, find_profile,
                     capabilities, require_feature)
from . import FORMAT_VERSION

MAX_EXPECT = 256         # the most original bytes a recipe may quote (FWMOD-SPEC "Icom bytes")
HEX_RE = re.compile(r"^(?:[0-9a-f]{2})*$")
INT_RE = re.compile(r"^0x[0-9a-f]+$")
MD5_RE = re.compile(r"^[0-9a-f]{32}$")

OPS = ("replace_bytes", "replace_chunk_region", "write_into_padding", "set_pointer")
OP_KEYS = {
    "replace_bytes": {"space", "addr", "expect", "new"},
    "replace_chunk_region": {"space", "addr", "len", "expect_md5", "expect_fill", "new", "fill"},
    "write_into_padding": {"region", "at", "bytes"},
    "set_pointer": {"space", "addr", "expect", "value"},
}
RECIPE_KEYS = {"fwmod", "id", "title", "summary", "group", "restricted", "default", "warnings",
               "firmware", "generator", "ops"}


def md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def h(v: int) -> str:
    """Addresses and words in recipes and manifests: lowercase hex with 0x."""
    return f"{v:#x}"


def _int(v, what: str) -> int:
    if not isinstance(v, str) or not INT_RE.fullmatch(v):
        raise RecipeError(f"{what}: {v!r} is not a lowercase hex string like \"0x1f\"", "E_HEX")
    return int(v, 16)


def _hex(v, what: str) -> bytes:
    if not isinstance(v, str) or not HEX_RE.fullmatch(v):
        raise RecipeError(f"{what}: not lowercase hex with an even number of digits", "E_HEX")
    return bytes.fromhex(v)


def identify(container: bytes) -> Identity:
    prof = find_profile(md5(container))
    codec = get_codec(prof.codec if prof else None, container)
    image = codec.decode(container)
    return Identity(codec.model, codec.release(container, image), md5(container))


# --- recipes ---------------------------------------------------------------------------------

@dataclass
class Recipe:
    data: dict
    file_md5: str
    source: str

    @property
    def id(self) -> str:
        return self.data["id"]


def load_recipe(path_or_bytes, source: str = "") -> Recipe:
    raw = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    try:
        j = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RecipeError(f"{source or path_or_bytes}: not JSON ({e})", "E_RECIPE") from None
    validate_recipe(j)
    return Recipe(j, md5(raw), source or str(path_or_bytes))


def recipe_bytes(j: dict) -> bytes:
    """How the generators write a recipe: sorted keys, two-space indent, LF, ASCII only.

    Any JSON reader accepts it; the fixed layout only matters because the manifest records
    each recipe file's MD5, and the golden vectors include those."""
    return (json.dumps(j, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode()


def validate_recipe(j: dict) -> None:
    """Structure only (the spec's "well-formed"); whether it applies is the build's business."""
    def need(cond, msg, code="E_RECIPE"):
        if not cond:
            raise RecipeError(f"recipe {j.get('id', '?') if isinstance(j, dict) else '?'}: {msg}", code)

    need(isinstance(j, dict), "not a JSON object")
    need(type(j.get("fwmod")) is int and j["fwmod"] == FORMAT_VERSION, f"\"fwmod\" must be {FORMAT_VERSION}")
    need(not set(j) - RECIPE_KEYS, f"unknown key(s) {sorted(set(j) - RECIPE_KEYS)}")
    for k in ("id", "title", "summary"):
        need(isinstance(j.get(k), str) and j[k], f"missing \"{k}\"")
    need(re.match(r"^[a-z0-9][a-z0-9.-]*$", j["id"]) is not None, "id must be [a-z0-9.-]")
    need(isinstance(j.get("restricted"), bool), "\"restricted\" must be true or false")
    need(j.get("default") in ("on", "off"), "\"default\" must be \"on\" or \"off\"")
    need(not j["restricted"] or j["default"] == "off", "a restricted recipe must default off")
    need(isinstance(j.get("warnings"), list) and all(isinstance(w, str) for w in j["warnings"]),
         "\"warnings\" must be a list of strings")
    need(not j["restricted"] or j["warnings"], "a restricted recipe must carry its warning")
    need(j.get("group") is None or isinstance(j["group"], str), "\"group\" must be a string")
    fw = j.get("firmware")
    need(isinstance(fw, list) and fw, "\"firmware\" must list at least one identity")
    for f in fw:
        need(isinstance(f, dict) and isinstance(f.get("container_md5"), str) and MD5_RE.fullmatch(f["container_md5"]) and
             isinstance(f.get("version"), str) and isinstance(f.get("model"), str), "bad firmware identity")
    ops = j.get("ops")
    need(isinstance(ops, list) and ops, "\"ops\" must be a non-empty list")
    for i, op in enumerate(ops):
        what = f"op {i}"
        need(isinstance(op, dict) and op.get("op") in OPS, f"{what}: unknown op")
        kind = op["op"]
        # An unknown key may carry meaning a newer writer intended, so it is refused rather
        # than ignored: fail closed applies to the format too. "note" is free text.
        extra = set(op) - OP_KEYS[kind] - {"op", "note"}
        need(not extra, f"{what}: unknown key(s) {sorted(extra)}")
        if kind == "replace_bytes":
            need(isinstance(op.get("space"), str) and op["space"], f"{what}: bad space")
            _int(op.get("addr"), what)
            old, new = _hex(op.get("expect"), what), _hex(op.get("new"), what)
            need(0 < len(old) == len(new), f"{what}: expect and new must be the same length", "E_REPLACE_LENGTH")
            need(len(old) <= MAX_EXPECT, f"{what}: quotes {len(old)} original bytes; the "
                 f"limit is {MAX_EXPECT} (use replace_chunk_region with expect_md5)", "E_EXPECT_TOO_LONG")
        elif kind == "replace_chunk_region":
            need(isinstance(op.get("space"), str) and op["space"], f"{what}: bad space")
            _int(op.get("addr"), what)
            n = op.get("len")
            need(type(n) is int and 0 < n <= 0x100000, f"{what}: bad len")
            need(("expect_md5" in op) != ("expect_fill" in op), f"{what}: one of expect_md5 "
                 "or expect_fill")
            need(("new" in op) != ("fill" in op), f"{what}: one of new or fill")
            if "expect_md5" in op:
                need(isinstance(op["expect_md5"], str) and MD5_RE.fullmatch(op["expect_md5"]), f"{what}: bad expect_md5")
            for k in ("expect_fill", "fill"):
                if k in op:
                    need(type(op[k]) is int and 0 <= op[k] <= 255, f"{what}: bad {k}")
            if "new" in op:
                need(len(_hex(op["new"], what)) == n, f"{what}: new is not len bytes")
        elif kind == "write_into_padding":
            need(isinstance(op.get("region"), str), f"{what}: missing region")
            _int(op.get("at"), what)
            need(len(_hex(op.get("bytes"), what)) > 0, f"{what}: empty bytes")
        elif kind == "set_pointer":
            need(isinstance(op.get("space", "body"), str), f"{what}: bad pointer space")
            need(_int(op.get("addr"), what) % 4 == 0, f"{what}: pointer not word-aligned")
            need(_int(op.get("expect"), what) <= 0xffffffff and
                 _int(op.get("value"), what) <= 0xffffffff, f"{what}: pointer exceeds u32")


# --- the image being built -------------------------------------------------------------------

@dataclass
class Change:
    space: str
    start: int
    end: int
    recipe: str
    op: int
    kind: str
    old: bytes
    new: bytes


@dataclass
class Build:
    """Stock container in, sealed container out. Use: Build(stock).apply(r)...; seal()."""
    stock: bytes
    profile: Profile | None = None
    allow_restricted: bool = False
    identity: Identity = field(init=False)
    image: Image = field(init=False)
    codec: object = field(init=False)
    stock_lengths: dict = field(init=False)
    changes: list[Change] = field(default_factory=list)
    recipes: list[Recipe] = field(default_factory=list)
    groups: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        digest = md5(self.stock)
        if self.profile is None:
            self.profile = find_profile(digest)
        if self.profile is None:
            raise RecipeError(f"no fwmod profile for MD5 {digest}", "E_UNKNOWN_FIRMWARE")
        if self.profile.identity.container_md5 != digest:
            raise RecipeError("profile is for a different file", "E_MD5_MISMATCH")
        self.codec = get_codec(self.profile.codec)
        self.image = self.codec.decode(self.stock)
        self.identity = Identity(self.codec.model, self.codec.release(self.stock, self.image), digest)
        if self.identity.model != self.profile.identity.model:
            raise RecipeError("table is for another radio", "E_WRONG_RADIO")
        if self.identity.version != self.profile.identity.version:
            raise RecipeError("table is for another release", "E_WRONG_RELEASE")
        self.stock_lengths = {name:len(space.data) for name,space in self.image.spaces.items()}
        self.profile.check_image(self.image)
        self.codec.validate_table(self.profile, self.image)
        for reg in self.profile.regions.values():
            self._check_region(reg)

    @property
    def body(self):
        """Compatibility view; the engine itself operates on arbitrary named spaces."""
        return self.image.spaces["body"].data

    @property
    def flash(self):
        return self.image.spaces["flash"].data

    def _space(self, space):
        if space not in self.image.spaces:
            raise RecipeError(f"unknown address space {space}", "E_BOUNDS")
        s = self.image.spaces[space]
        return s.data, s.base

    def read(self, space, addr, n):
        buf, base = self._space(space)
        return bytes(buf[addr-base:addr-base+n])

    def _bounds(self, space, addr, n, what):
        self._space(space)
        s = self.image.spaces[space]
        hi = min(s.limit, s.base + len(s.data))
        if n < 0 or addr < s.write_start or addr + n > hi:
            raise RecipeError(f"{what}: {space} {addr:#x}+{n:#x} is outside writable range "
                              f"{s.write_start:#x}-{hi:#x}", "E_BOUNDS")

    def _check_region(self, reg):
        self._space(reg.space)
        s = self.image.spaces[reg.space]
        if reg.kind == "padding":
            self._bounds(reg.space, reg.start, reg.end-reg.start, f"region {reg.id}")
            if any(self.read(reg.space, reg.start, reg.end-reg.start)):
                raise RecipeError(f"region {reg.id} is not all zero", "E_PADDING_NOT_ZERO")
        elif not s.grow or reg.start < s.base + len(s.data) or reg.end > s.limit:
            raise RecipeError(f"free-ram region {reg.id} overlaps stock or exceeds limit", "E_BOUNDS")

    def _write(self, space: str, addr: int, new: bytes, recipe: str, op: int, kind: str) -> None:
        end = addr + len(new)
        for c in self.changes:
            if c.space == space and c.start < end and addr < c.end:
                raise RecipeError(f"{recipe} op {op}: {space} {addr:#x}-{end:#x} overlaps "
                                  f"{c.recipe} op {c.op} ({c.start:#x}-{c.end:#x})", "E_OVERLAP")
        buf, base = self._space(space)
        old = bytes(buf[addr - base:end - base])
        buf[addr - base:end - base] = new
        self.changes.append(Change(space, addr, end, recipe, op, kind, old, bytes(new)))

    # -- recipes --

    def apply(self, recipe: Recipe) -> "Build":
        """All of the recipe or none of it: on any refusal the image is left as it was."""
        j = recipe.data
        validate_recipe(j)
        models = [f for f in j["firmware"] if f["model"] == self.identity.model]
        if not models:
            raise RecipeError(f"{recipe.id} is for another radio", "E_WRONG_RADIO")
        if not any(f == self.identity.as_json() for f in models):
            supported = ", ".join(f["version"] for f in models)
            raise RecipeError(f"{recipe.id} is for {supported}, not {self.identity.version}", "E_WRONG_RELEASE")
        if j["restricted"] and not self.allow_restricted:
            raise RecipeError(f"{recipe.id} is restricted and was not allowed: "
                              f"{j['warnings'][0]}", "E_RESTRICTED")
        if j.get("group") and j["group"] in self.groups:
            raise RecipeError(f"{recipe.id} and {self.groups[j['group']]} are both "
                              f"\"{j['group']}\" recipes; pick one", "E_GROUP")
        saved = ({k: bytearray(v.data) for k, v in self.image.spaces.items()}, list(self.changes))
        try:
            for i, op in enumerate(j["ops"]):
                self._op(recipe.id, i, op)
        except RecipeError:
            buffers, self.changes = saved
            for k, data in buffers.items():
                self.image.spaces[k].data = data
            raise
        if j.get("group"):
            self.groups[j["group"]] = recipe.id
        self.recipes.append(recipe)
        return self

    def _op(self, rid: str, i: int, op: dict) -> None:
        what = f"{rid} op {i} ({op['op']})"
        kind = op["op"]
        if kind == "replace_bytes":
            space, addr = op["space"], _int(op["addr"], what)
            old, new = bytes.fromhex(op["expect"]), bytes.fromhex(op["new"])
            self._bounds(space, addr, len(old), what)
            got = self.read(space, addr, len(old))
            if got != old:
                raise RecipeError(f"{what}: {space} {addr:#x} holds {got.hex()}, expected "
                                  f"{old.hex()}: not the firmware this recipe was made for", "E_EXPECT_MISMATCH")
            self._write(space, addr, new, rid, i, kind)
        elif kind == "replace_chunk_region":
            space, addr, n = op["space"], _int(op["addr"], what), op["len"]
            self._bounds(space, addr, n, what)
            got = self.read(space, addr, n)
            if "expect_md5" in op and md5(got) != op["expect_md5"]:
                raise RecipeError(f"{what}: {space} {addr:#x}+{n:#x} has MD5 {md5(got)}, "
                                  f"expected {op['expect_md5']}", "E_MD5_MISMATCH")
            if "expect_fill" in op and got != bytes([op["expect_fill"]]) * n:
                raise RecipeError(f"{what}: {space} {addr:#x}+{n:#x} is not all "
                                  f"{op['expect_fill']:#04x}", "E_EXPECT_MISMATCH")
            new = bytes.fromhex(op["new"]) if "new" in op else bytes([op["fill"]]) * n
            self._write(space, addr, new, rid, i, kind)
        elif kind == "write_into_padding":
            reg = self.profile.regions.get(op["region"])
            if reg is None:
                raise RecipeError(f"{what}: this firmware's profile has no region "
                                  f"\"{op['region']}\"", "E_NO_TABLE")
            at, data = _int(op["at"], what), bytes.fromhex(op["bytes"])
            if at < reg.start or at + len(data) > reg.end:
                raise RecipeError(f"{what}: {len(data)} bytes at {at:#x} do not fit region "
                                  f"{reg.id} ({reg.start:#x}-{reg.end:#x})", "E_BOUNDS")
            s = self.image.spaces[reg.space]
            if reg.kind == "free-ram" and at + len(data) > s.base + len(s.data):
                s.data.extend(bytes(at + len(data) - s.base - len(s.data)))
            if any(self.read(reg.space, at, len(data))):
                raise RecipeError(f"{what}: {reg.space} {at:#x}+{len(data):#x} in {reg.id} is "
                                  "already used", "E_PADDING_NOT_ZERO")
            self._write(reg.space, at, data, rid, i, kind)
        elif kind == "set_pointer":
            addr, space = _int(op["addr"], what), op.get("space", "body")
            self._bounds(space, addr, 4, what)
            order = self.image.spaces[space].byteorder
            got = int.from_bytes(self.read(space, addr, 4), order)
            if got != _int(op["expect"], what):
                raise RecipeError(f"{what}: {space} {addr:#x} holds {got:#x}, expected "
                                  f"{op['expect']}", "E_EXPECT_MISMATCH")
            self._write(space, addr, _int(op["value"], what).to_bytes(4, order), rid, i, kind)

    # -- sealing --

    def seal(self) -> tuple[bytes, dict]:
        """The output container and its manifest. Raises RecipeError if it does not fit."""
        out = self.codec.encode(self.stock, self.image)
        self.codec.verify(self.stock, out, self.image)
        return out, self.manifest(out)

    def budget(self, out: bytes) -> dict:
        used = {}
        for c in self.changes:
            if c.kind == "write_into_padding":
                for reg in self.profile.regions.values():
                    if reg.space == c.space and reg.start <= c.start < reg.end:
                        used[reg.id] = used.get(reg.id, 0) + (c.end - c.start)
        return {
            **self.codec.budget(self.stock, out, self.image),
            "regions": {r.id: {"space": r.space, "kind": r.kind, "start": h(r.start),
                               "end": h(r.end), "size": r.end - r.start,
                               "used": used.get(r.id, 0), "evidence": r.evidence}
                        for r in self.profile.regions.values()},
        }

    def manifest(self, out: bytes) -> dict:
        return {
            "fwmod": FORMAT_VERSION,
            "stock": {**self.identity.as_json(), "size": len(self.stock)},
            "output": {"container_md5": md5(out), "size": len(out),
                       **self.codec.summary(out, self.image)},
            "recipes": [{"id": r.id, "title": r.data["title"], "file_md5": r.file_md5,
                         "restricted": r.data["restricted"], "warnings": r.data["warnings"],
                         "generator": r.data.get("generator")} for r in self.recipes],
            "changes": [{"space": c.space, "start": h(c.start), "end": h(c.end),
                         "bytes": c.end - c.start, "recipe": c.recipe, "op": c.op,
                         "kind": c.kind, "old_md5": md5(c.old), "new_md5": md5(c.new)}
                        for c in sorted(self.changes, key=lambda c: (c.space, c.start))],
            "budget": self.budget(out),
        }

    def diff_text(self) -> str:
        """What changed against stock, one block per range, for a person to review.

        Bytes are shown when a range is short (64 bytes or fewer), MD5s otherwise; the
        file stays on the user's machine, so quoting their own firmware here is fine."""
        lines = [f"fwmod diff against stock {self.identity.model} {self.identity.version} "
                 f"({self.identity.container_md5})"]
        for c in sorted(self.changes, key=lambda c: (c.space, c.start)):
            n = c.end - c.start
            lines.append(f"{c.space} {c.start:#010x}-{c.end:#010x} ({n} bytes)  "
                         f"{c.recipe} op {c.op} {c.kind}")
            if n <= 64:
                lines.append(f"  - {c.old.hex()}")
                lines.append(f"  + {c.new.hex()}")
            else:
                lines.append(f"  - md5 {md5(c.old)}"
                             f"{' (all zero)' if not any(c.old) else ''}")
                lines.append(f"  + md5 {md5(c.new)}")
        for name, space in self.image.spaces.items():
            if len(space.data) != self.stock_lengths[name]:
                lines.append(f"{name} length {self.stock_lengths[name]} -> {len(space.data)} "
                             f"(ends {space.base + len(space.data):#x})")
        return "\n".join(lines) + "\n"


def stock_copy(stock: bytes) -> bytes:
    """"Revert": the user's own stock file, checked and returned untouched.

    Untouched rather than re-sealed: Icom's own bytes are the safest thing to put back, and
    the radio's updater already accepts them. The checks are the ones a build makes first."""
    Build(stock)
    return stock

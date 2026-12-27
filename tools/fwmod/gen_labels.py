"""The labels recipe: rename items in the radio's SET menus.

Three tables hold the English text the SET lists draw (notes/ui-menu.md), each found per
release by sdk/tools/find_menu_tables.py's anchors:

  catalog   g_settings_item_catalog, 20-byte {action, query, flags, en, jp}: rows such as
            Firmware Update, Format, Unmount (en at +0xc)
  screen    g_screen_descriptor_table, 24-byte records: a screen's title (+8, e.g. "SD CARD")
            and the label its parent list shows for it (+0xc, e.g. "\\x06SD Card": the first
            byte is an icon and is kept)
  setting   the settings value table (0x40-byte records, 326 of them), name at +0x28,
            e.g. "Beep Level"

A rename names the stock English text. Every table field that points at a string equal to it
is changed, so "Format" means the one row, and a string two screens share changes in both.

How the text is written, and why:
- **Same length or shorter: in place**, padded with NULs to the old length. Nothing moves, and
  every other place the firmware draws that string (a dialog, a title) changes with it, which
  is what renaming an item means. Refused if anything points *inside* the string, since a
  merged suffix (another string ending in it) would change too; such a string is relocated.
- **Longer: relocated** to the fwmod-ram region (above the firmware's RAM, gen_profile.py),
  NUL-terminated, word-aligned, in the order given; each table field is repointed with
  set_pointer. Other references (code literals) keep the old text, and the recipe's summary
  counts them.
- **Refused:** anything not printable ASCII (the UI font is ASCII and these tables are
  English); text longer than the longest string its table already holds, so it fits where
  the firmware already draws text that long; a name that matches nothing.

Safety: a label must not make a transmit- or safety-related item say something it does not
do. Renaming one whose stock text names such a function (TX, power, tuner, VOX, split, time-
out, ...) is refused unless the caller passes allow_tx_related, and every labels recipe
carries LABEL_WARNING for the wizard to show.
"""

from __future__ import annotations

import re
import struct

from .engine import RecipeError, h
from .tables import require_feature

LABEL_WARNING = (
    "Labels must not misdescribe what an item does. Do not rename transmit- or safety-related "
    "items (TX, power, tuner, VOX, split, time-out timers, emergency) so that their meaning "
    "changes; the radio's behaviour is not changed by a label, only what it says.")

TX_WORDS = re.compile(r"\b(TX|RF|POWER|PWR|TUNER|TUNE|VOX|SPLIT|PTT|TIME-OUT|TIMER|EMERGENCY|"
                      r"\d+KHZ|ANT|ALC|DRIVE|BAND EDGE|INHIBIT|KEY|KEYING|BK-IN|SEND|TRANSMIT)\b")
PRINTABLE = re.compile(r"^[\x20-\x7e]+$")


def _word(body: bytes, a: int, base: int) -> int:
    return struct.unpack_from("<I", body, a - base)[0]


def _cstr(body: bytes, a: int, base: int) -> bytes | None:
    o = a - base
    if not 0 <= o < len(body):
        return None
    e = body.find(b"\0", o)
    return body[o:e] if e >= 0 else None


def resolve_tables(body: bytes, feature: dict) -> list[dict]:
    base = int(feature['body_base'],16)
    result=[]
    for desc in feature['tables']:
        d=dict(desc)
        if 'base' not in d:
            anchor=d['locator']; target=body.find(b'\0'+anchor['anchor'].encode('ascii')+b'\0')
            if target < 0: raise RecipeError('settings table: anchor not found', 'E_TABLE')
            p=base+target+1
            words=struct.unpack_from(f'<{len(body)//4}I',body)
            hits=[]
            for i,w in enumerate(words):
                start=base+4*i-d['field']-anchor['index']*d['record']
                off=start-base+(anchor['index']+1)*d['record']+d['field']
                if w==p and 0<=off<=len(body)-4 and _cstr(body,_word(body,base+off,base),base)==anchor['next'].encode('ascii'):
                    hits.append(start)
            if len(hits)!=1: raise RecipeError('settings table: unique anchor not found', 'E_TABLE')
            d['base']=h(hits[0])
        end=int(d['base'],16)-base+d['record']*d['count']
        if int(d['base'],16)<base or end>len(body):
            raise RecipeError('label table extends outside body','E_TABLE')
        result.append(d)
    return result


def fields(body: bytes, feature: dict) -> list[tuple]:
    base = int(feature['body_base'],16)
    res=[]
    for d in resolve_tables(body,feature):
        for i in range(d['count']):
            fa=int(d['base'],16)+i*d['record']+d['field']
            p=_word(body,fa,base); text=_cstr(body,p,base)
            if not text: continue
            icon=text[:1] if d['icon'] and text[0]<feature['icon_below'] else b''
            res.append((d['name'],i+d['index_base'],fa,p,icon,text[len(icon):]))
    # Preserve the original field order: each screen title followed by its label.
    order={d['name']:i for i,d in enumerate(feature['tables'])}
    return sorted(res,key=lambda e:(min(order[e[0]],order.get('screen-title',999)) if e[0].startswith('screen-') else order[e[0]],e[1],order[e[0]]))


def labels_recipe(body: bytes, identity: dict, regions: dict, tables: dict,
                  renames: list[tuple[str, str]], allow_tx_related: bool = False) -> dict:
    """`tables` = {"catalog", "screens", "settings"} addresses; renames = [(from, to)]."""
    feature = require_feature(identity, 'labels')
    entries = fields(body, feature)
    cap = {d['name'].split('-')[0]:d['max_length'] for d in feature['tables']}
    base = int(feature['body_base'],16)
    words = struct.unpack_from(f"<{len(body) // 4}I", body)
    ram = regions[feature['relocation_region']]
    cursor = ram.start
    ops, notes, seen = [], [], set()
    for frm, to in renames:
        if frm in seen:
            raise RecipeError(f"label \"{frm}\" is renamed twice")
        seen.add(frm)
        if not PRINTABLE.match(to) or not PRINTABLE.match(frm):
            raise RecipeError(f"label \"{frm}\" -> \"{to}\": printable ASCII only")
        hit = [e for e in entries if e[5] == frm.encode()]
        if not hit:
            raise RecipeError(f"no menu item is labelled \"{frm}\" in this firmware")
        if not allow_tx_related and (TX_WORDS.search(frm.upper()) or TX_WORDS.search(to.upper())):
            raise RecipeError(f"\"{frm}\" -> \"{to}\" names a transmit- or safety-related "
                              "item; refused without allow_tx_related")
        limit = min(cap[e[0].split("-")[0]] for e in hit)
        if len(to) > limit:
            raise RecipeError(f"\"{to}\" is {len(to)} characters; the longest text these rows "
                              f"already show is {limit}")
        for p in sorted({e[3] for e in hit}):
            group = [e for e in hit if e[3] == p]
            icon = group[0][4]
            old = icon + frm.encode() + b"\0"
            new_text = icon + to.encode()
            interior = [i for i, w in enumerate(words) if p < w < p + len(old)]
            refs = sum(1 for w in words if w == p) - len(group)
            if len(new_text) < len(old) and not interior:
                ops.append({"op": "replace_bytes", "space": "body", "addr": h(p),
                            "expect": old.hex(),
                            "new": (new_text + bytes(len(old) - len(new_text))).hex(),
                            "note": f"\"{frm}\" -> \"{to}\" in place "
                                    f"({', '.join(f'{t} {i:#x}' for t, i, *_ in group)})"})
                notes.append(f"{frm} -> {to}: in place"
                             + (f", also wherever else it is used ({refs} more)" if refs else ""))
                continue
            data = new_text + b"\0"
            at = (cursor + feature['alignment']-1) & ~(feature['alignment']-1)
            if at + len(data) > ram.end:
                raise RecipeError("the new labels do not fit fwmod-ram")
            cursor = at + len(data)
            ops.append({"op": "write_into_padding", "region": feature["relocation_region"], "at": h(at),
                        "bytes": data.hex(), "note": f"\"{to}\""})
            for table, idx, fa, *_ in group:
                ops.append({"op": "set_pointer", "addr": h(fa), "expect": h(p), "value": h(at),
                            "note": f"{table} {idx:#x}: \"{frm}\" -> \"{to}\""})
            notes.append(f"{frm} -> {to}: relocated"
                         + (f"; {refs} other reference(s) keep \"{frm}\"" if refs else ""))
    return {
        "fwmod": 1,
        "id": "labels",
        "title": "Menu labels",
        "summary": "; ".join(notes),
        "group": "labels",
        "restricted": False,
        "default": "off",
        "warnings": [LABEL_WARNING],
        "firmware": [identity],
        "generator": {"name": "labels", "version": 1,
                      "params": {"renames": [list(r) for r in renames],
                                 "allow_tx_related": allow_tx_related}},
        "ops": ops,
    }


def settings_table(body: bytes) -> int:
    """Legacy discovery helper; release-backed generators use resolve_tables()."""
    from .tables import profiles
    for prof in profiles():
        f=prof.features.get('labels')
        if f and prof.facts.get('body_length')==len(body):
            return int(next(d['base'] for d in resolve_tables(body,f) if d['name']=='setting'),16)
    raise RecipeError('settings table: no matching proven release table', 'E_NO_TABLE')

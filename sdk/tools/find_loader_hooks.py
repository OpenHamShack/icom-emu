#!/usr/bin/env python3
"""Re-find the loader/runtime hooks, including FUNCTION, in a supplied stock release.

No firmware signatures are kept in source. Like machines/ic7300/tools/fw_profile.py,
normalized A32 instruction anchors come from the user's traced 1.42 reference at run
time. Unlike its scored search, this requires an exact, unique masked match and
agreement between witnesses. Branch displacements, PC-relative offsets and address
words are ignored; opcodes, registers and other immediates must agree. Menu/table
anchors are independently found by find_menu_tables.py.

  find_loader_hooks.py TARGET.dat --reference STOCK_142.dat --output PROFILE.json
  find_loader_hooks.py TARGET.dat --reference STOCK_142.dat --check PROFILE.json

Only addresses, release values, descriptions and hashes leave memory. No bodies or instruction
slices are written. An unmatched/ambiguous anchor stops generation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
from pathlib import Path

import numpy as np
from find_menu_tables import BASE, Image, find, load

REPO = Path(__file__).resolve().parents[2]
SEED = REPO / 'sdk/loader/profiles/1.42.json'

# Names already established by the menu finder's string, record-shape and code anchors.
MENU = {
    'CATALOG_BASE': 'g_settings_item_catalog',
    'REGISTRY_SD_CARD': 'registry[SD CARD]', 'REGISTRY_ORIG_LIST': 'SD CARD row list',
    'GAP_END': 'padding gap end', 'COMMAND_TABLE': 'g_system_command_table',
    'ZONE_COMMAND_TABLE': 'g_touch_zone_command_table',
    'MENU_DRAW_CALL_SITE': 'screen-draw switch: bl menu_screen_draw',
    'FUNCTION_DRAW_CALL_SITE': 'screen-draw switch: bl function_screen_draw',
    'MENU_TILE_HANDLER_ORIG': 'menu tile handler (command 0x37)',
    'fw_settings_catalog': 'g_settings_item_catalog',
    'fw_settings_registry': 'g_settings_category_registry',
    'fw_screen_descriptors': 'g_screen_descriptor_table',
    'fw_system_command_table': 'g_system_command_table',
    'fw_menu_screen_draw': 'menu_screen_draw', 'fw_function_screen_draw': 'function_screen_draw',
    'fw_menu_tile_cmd': 'menu tile handler (command 0x37)',
    'fw_key_beep': 'key_beep', 'fw_menu_page': 'menu page', 'fw_touch_slot': 'touch slot',
    'fw_push_or_hold_arm': 'push_or_hold_arm', 'fw_menu_open_screen': 'menu_open_screen',
    'fw_ui_redraw_all': 'ui redraw-all flag', 'fw_menu_draw_state': 'menu draw state',
    'fw_menu_draw_prev': 'menu draw state (previous)', 'fw_part_text': 'part_text',
}
COMMANDS = (0x4d, 0x4e, 0x34, 0x24, 0x26, 0x53, 0x08, 0x50, 0x51, 0x0b)


def masks(words):
    m = np.full(words.shape, 0xffffffff, dtype=np.uint32)
    m[((words >> 25) & 7) == 5] = 0xff000000  # B/BL/BLX
    pc = (((words >> 26) & 3) == 1) & (((words >> 16) & 15) == 15)
    alu = ((words & 0x0fef0000) == 0x028f0000) | ((words & 0x0fef0000) == 0x024f0000)
    m[pc | alu] = 0xfffff000
    m[(words >= 0x20000000) & (words < 0x20800000)] = 0
    return m


class Anchors:
    def __init__(self, reference: bytes, target: bytes):
        self.ref, self.target = Image(reference), Image(target)
        self.rw = np.frombuffer(reference[:len(reference) & ~3], dtype='<u4')
        self.tw = np.frombuffer(target[:len(target) & ~3], dtype='<u4')
        self.rm = masks(self.rw)
        self.cache = {}
        self.loads = {}
        # Only actual literal loads in executable code are witnesses, not nearby data.
        for a in range(BASE, BASE + 0x190000, 4):
            value = self.ref.ldr_literal(a)
            if value is not None and BASE <= value < 0x20800000:
                self.loads.setdefault(value, []).append(a)

    def code(self, addr: int):
        if addr in self.cache:
            return self.cache[addr]
        index = (addr - BASE) // 4
        # A function can have changed farther from the anchor. Each window must
        # independently match exactly and uniquely; all successful windows must agree.
        witnesses = []
        for before, after in ((0, 16), (8, 8), (4, 12), (0, 8), (4, 4)):
            lo, hi = index - before, index + after
            if lo < 0:
                continue
            keys = [k for k in range(lo, hi) if self.rm[k] != 0]
            if len(keys) < 7:
                continue
            candidates = np.arange(before, len(self.tw) - after, dtype=np.int64)
            for k in sorted(keys, key=lambda k: int(self.rm[k]).bit_count(), reverse=True):
                candidates = candidates[(self.tw[candidates + k - index] & self.rm[k]) ==
                                        (self.rw[k] & self.rm[k])]
                if not len(candidates):
                    break
            if len(candidates) == 1:
                witnesses.append((BASE + int(candidates[0]) * 4, before, after))
        if not witnesses or len({w[0] for w in witnesses}) != 1:
            raise LookupError(f'A32 anchor {addr:#x}: no unique agreeing instruction windows')
        a, before, after = witnesses[0]
        desc = (f'exact unique normalized A32 window at traced 1.42 {addr:#x}, '
                f'{before} words before/{after} from anchor; '
                'mask B/BL displacement, PC-relative offsets, address words')
        self.cache[addr] = a, desc
        return a, desc

    def pointer(self, value: int):
        votes = []
        for a in self.loads.get(value, []):
            try:
                target, desc = self.code(a)
            except LookupError:
                continue
            v = self.target.ldr_literal(target)
            if v is not None and BASE <= v < 0x20800000:
                votes.append((v, target, desc))
                if len(votes) == 3:
                    break
        if not votes:
            # Some startup/RTX pointers are table words rather than PC-relative
            # loads. Match their surrounding relocation-masked instruction run.
            for index in np.nonzero(self.rw == value)[0]:
                try:
                    target, desc = self.code(BASE + int(index) * 4)
                except LookupError:
                    continue
                v = self.target.word(target)
                if BASE <= v < 0x20800000:
                    votes.append((v, target, desc))
        if not votes or len({v[0] for v in votes}) != 1:
            raise LookupError(f'pointer {value:#x}: no agreeing literal-load witnesses')
        v, a, desc = votes[0]
        return v, f'literal loaded at {a:#x}; {desc}; {len(votes)} agreeing witnesses'


def profile(reference: bytes, target: bytes, stock: bytes, seed: dict):
    match = re.search(rb'IC-7300 Ver\0(\d\.\d\d)\0', target)
    if not match:
        raise ValueError('no unique IC-7300 version tag')
    release = match[1].decode()
    menu = find(Image(target))
    img = Image(target)
    anchors = Anchors(reference, target)
    result = {}

    def add(name, value, how):
        result[name] = {'value': hex(value), 'anchor': how}

    def val(name):
        return int(result[name]['value'], 16)

    for name, key in MENU.items():
        a, desc = menu[key]
        add(name, a, f'find_menu_tables: {key}: {desc}')
    # FUNCTION's stock eleven-zone list: first zone id 0xf5 and geometry.
    # Derive its registry by the pointer+count pair, not a release-relative delta.
    first = img.find_one(struct.pack('<5H', 0xf5, 7, 96, 33, 122), 'FUNCTION first rectangle', 2)
    rects = tuple(first + 10 * i for i in range(11))
    zlist = img.find_one(struct.pack('<11I', *rects), 'FUNCTION eleven-rectangle pointer list', 4)
    entry = img.find_one(struct.pack('<2I', zlist, 11), 'FUNCTION zone registry {list,11}', 4)
    add('FUNCTION_ZONE_LIST', zlist, 'unique pointer list to eleven FUNCTION rectangles starting {0xf5,7,96,33,122}')
    add('FUNCTION_ZONE_ENTRY', entry, 'unique {FUNCTION_ZONE_LIST,11} registry entry')
    add('fw_function_zone_count', entry + 4, 'FUNCTION_ZONE_ENTRY + count-field offset 4')
    for i, rect in enumerate(rects):
        add(f'FUNCTION_ZONE_RECTS_{i}', rect, f'FUNCTION_ZONE_LIST[{i}], contiguous ten-byte rectangle')
    for i, cmd in enumerate(COMMANDS):
        add(f'FUNCTION_HANDLERS_{i}', img.word(val('COMMAND_TABLE') + cmd * 8 + 4),
            f'g_system_command_table[{cmd:#x}].handler; FUNCTION slot {i}')
    for name, cmd in [('MENU_TILE_ENTRY', 0x37), ('MENU_DOT_ENTRY', 0x38)]:
        add(name, val('COMMAND_TABLE') + cmd * 8, f'g_system_command_table[{cmd:#x}]')
    dot = img.word(val('MENU_DOT_ENTRY') + 4)
    add('MENU_DOT_HANDLER_ORIG', dot, 'g_system_command_table[0x38].handler')
    add('fw_menu_dot_cmd', dot, 'g_system_command_table[0x38].handler')
    # The next soft-key-label table begins immediately after the zone-command table.
    add('ZONE_COMMAND_END', anchors.pointer(int(seed['addresses']['ZONE_COMMAND_END']['value'], 16))[0],
        anchors.pointer(int(seed['addresses']['ZONE_COMMAND_END']['value'], 16))[1])
    catalog_index = (menu['padding gap start'][0] - val('CATALOG_BASE') + 19) // 20
    for name, offset in [('NEW_CATALOG_RECORD', catalog_index * 20),
                         ('NEW_LIST_ADDR', catalog_index * 20 + 15 * 20),
                         ('NEW_LABEL_ADDR', catalog_index * 20 + 15 * 20 + 36)]:
        add(name, val('CATALOG_BASE') + offset, f'g_settings_item_catalog + {offset:#x}; reserved catalog slots and 9-word row list')
    # Reset vector layout is architectural; handlers are read through its LDR literals.
    for name, offset in [('VECTOR_DABT', 0x30), ('VECTOR_PABT', 0x2c),
                         ('FW_VECTOR_DABT_LITERAL', 0x30), ('FW_VECTOR_PABT_LITERAL', 0x2c)]:
        add(name, BASE + offset, f'A32 VBAR + {offset:#x}, validated ldr pc vector')
    for name, vector in [('VECTOR_DABT_ORIG','VECTOR_DABT'), ('VECTOR_PABT_ORIG','VECTOR_PABT'),
                         ('FW_STOCK_DABT','VECTOR_DABT'), ('FW_STOCK_PABT','VECTOR_PABT')]:
        add(name, img.word(val(vector)), f'handler read from {vector}')
    add('BODY_BASE', BASE, 'container decompressed body load address (base-loader contract)')
    add('LOADER_ADDR', 0x20600000, 'SDK ABI loader block, hb/abi.h and loader.ld')
    for name, key in [('test_ok_line0', b'The USB SEND/Keying settings were'),
                      ('test_picker_title', b'PLAYER SET')]:
        add(name, img.cstr_addr(key), f'unique string {key!r}')
    add('test_picker_list', img.word(val('fw_settings_registry') + 0x40 * 12 + 4),
        'g_settings_category_registry[0x40].list')
    for name, site in [('fw_ssif_rx0L_ring_push36', 'AUDIO_CALL_SITE'),
                       ('fw_voice_txr_push', 'TXR_CALL_SITE')]:
        address, how = anchors.code(int(seed['addresses'][site]['value'], 16))
        add(name, img.branch_target(address), f'BL target of {site}; {how}')
    pump, how = anchors.code(int(seed['addresses']['fw_civ_tx_pump']['value'], 16))
    inp, _ = anchors.code(int(seed['addresses']['INPUT_CALL_SITE']['value'], 16))
    idle_calls = img.bl_callers(pump, inp, inp + 0x100)
    if len(idle_calls) != 1:
        raise LookupError('idle-loop civ_tx_pump call not unique')
    add('IDLE_CALL_SITE', idle_calls[0], f'only BL to fw_civ_tx_pump in input-call idle loop; {how}')
    fields = {
        'fw_mode_byte': (0x203deeb8, 0xb), 'fw_data_mode': (0x203deeb8, 0xc),
        'fw_current_screen': (0x203de174, 0xb), 'test_nb_state': (0x203de174, 2),
        'fw_menu_mode': (0x2039035c, 2), 'fw_tick_ms': (0x20390a70, 8),
        'probe_CIV_DRV_POS': (0x20390039, 2), 'probe_REGION_CODE': (0x20390214, -2),
        'probe_CIV_OWN_ADDRESS': (0x203de4cc, 0x59),
    }
    for name, (base, offset) in fields.items():
        address, how = anchors.pointer(base)
        add(name, address + offset, f'structure field {offset:+#x} from base; {how}')
    errors = []
    for name, row in seed['addresses'].items():
        if name in result:
            continue
        addr = int(row['value'], 16)
        try:
            if name == 'probe_BODY_VER_142':
                a, how = BASE + match.start(), 'unique IC-7300 Ver\\0<release>\\0 tag'
            elif addr < 0x20189000:
                a, how = anchors.code(addr)
            else:
                a, how = anchors.pointer(addr)
            add(name, a, how)
        except LookupError as e:
            errors.append(f'{name}: {e}')
    if errors:
        raise LookupError('\n'.join(errors))
    values = {}
    for suffix, label, kind in [('OK', b'The USB SEND/Keying settings were', 1),
                                ('ARM', b'Load the preset memory?', 2)]:
        text = img.cstr_addr(label)
        base = val('fw_message_records')
        records = [(a - 4 - base) // 0x4c for a in img.find_all(struct.pack('<I', text), 4)
                   if 0 <= a - 4 - base < 256 * 0x4c and (a - 4 - base) % 0x4c == 0]
        if len(records) != 1:
            raise LookupError(f'{suffix}: message record is not unique')
        record = records[0]
        base = val('fw_dialog_items')
        items = [i for i in range(0x80)
                 if img.d[base - BASE + i * 16] == kind and
                 img.d[base - BASE + i * 16 + 6] == record and
                 img.word(base + i * 16 + 8) == 0 and img.word(base + i * 16 + 12) == 0]
        if len(items) != 1:
            raise LookupError(f'{suffix}: hook-free type-{kind} dialog item is not unique')
        values[f'FW_DIALOG_RECORD_{suffix}'] = {
            'value': hex(record), 'anchor': f'unique message-record en[0] pointer to {label!r}'}
        values[f'FW_DIALOG_ITEM_{suffix}'] = {
            'value': hex(items[0]), 'anchor': f'unique hook-free type-{kind} item selecting FW_DIALOG_RECORD_{suffix}'}
    check = val('fw_voice_tx_check')
    # The older UI-side check returns 2 on the common reject arm; the
    # extracted 1.42 check added a separate rejection and renumbered it to 3.
    rejects = [a for a in range(check + 4, check + 0x100, 4)
               if img.word(a) == 0xe1a00004 and img.word(a + 4) == 0xe8bd81f0 and
               img.word(a - 4) & 0xffffff00 == 0xe3a04000]
    if len(rejects) != 1:
        raise LookupError('voice TX common rejection return is not unique')
    refusal = img.word(rejects[0] - 4) & 0xff
    if not 0 < refusal < 0x80:
        raise LookupError('voice TX rejection is not a firmware error code')
    values['FW_VOICE_TX_REFUSAL'] = {
        'value': hex(refusal),
        'anchor': 'fw_voice_tx_check common reject arm: mov r4,#code; mov r0,r4; pop {r4-r8,pc}'}
    checks = []
    for name, size in [(k, 4) for k in ('IDLE_CALL_SITE','INPUT_CALL_SITE','AUDIO_CALL_SITE',
                                       'TXR_CALL_SITE','MENU_DRAW_CALL_SITE','FUNCTION_DRAW_CALL_SITE')] + [('POWER_LOAD_SITE',8)]:
        a = val(name)
        checks.append({'address': name, 'length': size,
                       'md5': hashlib.md5(target[a-BASE:a-BASE+size]).hexdigest()})
    return {'version': release, 'container_md5': hashlib.md5(stock).hexdigest(),
            'body_md5': hashlib.md5(target).hexdigest(), 'catalog_index': catalog_index,
            'addresses': dict(sorted(result.items())), 'values': values, 'checks': checks}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('target', type=Path)
    ap.add_argument('--reference', type=Path, required=True)
    ap.add_argument('--output', type=Path)
    ap.add_argument('--check', type=Path)
    args = ap.parse_args()
    reference = load(args.reference)
    seed = json.loads(SEED.read_text())
    if hashlib.md5(args.reference.read_bytes()).hexdigest() != seed['container_md5']:
        ap.error('--reference must be the traced stock 1.42 container')
    p = profile(reference, load(args.target), args.target.read_bytes(), seed)
    if args.check:
        if p != json.loads(args.check.read_text()):
            raise SystemExit(f'profile differs: {args.check}')
        print(f'{p["version"]}: all {len(p["addresses"])} anchored addresses and checks agree')
    if args.output:
        args.output.write_text(json.dumps(p, indent=2) + '\n')
    if not args.output and not args.check:
        print(json.dumps(p, indent=2))


if __name__ == '__main__':
    main()

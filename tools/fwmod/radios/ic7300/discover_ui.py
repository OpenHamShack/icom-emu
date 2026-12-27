#!/usr/bin/env python3
"""Reproduce IC-7300 UI table evidence from privately supplied stock.

Print addresses, counts and hashes only. Never emits firmware or asset slices.
This is an investigation tool, not a fallback for an unknown firmware identity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from icom_fw.container import parse, CHUNK2_OFFSET, CHECKSUM_REGION_START

BASE = 0x20005000


class Search:
    def __init__(self, body):
        self.body = body

    def word(self, addr):
        if not BASE <= addr <= BASE + len(self.body) - 4:
            return 0
        return struct.unpack_from('<I', self.body, addr - BASE)[0]

    def text(self, addr):
        if not BASE <= addr < BASE + len(self.body):
            return None
        off = addr - BASE
        end = self.body.find(b'\0', off)
        return self.body[off:end] if 0 <= end - off < 128 else None

    def hits(self, signature, alignment=4):
        result = []
        off = self.body.find(signature)
        while off >= 0:
            if off % alignment == 0:
                result.append(BASE + off)
            off = self.body.find(signature, off + 1)
        return result

    def references(self, text):
        # Include distinct copies of a string; never pick the first copy silently.
        return sorted({a for p in self.hits(b'\0' + text + b'\0', 1)
                       for a in self.hits(struct.pack('<I', p + 1))})

    def check(self, addr, length):
        assert BASE <= addr < addr + length <= BASE + len(self.body)
        return dict(space='body', addr=hex(addr), length=length,
                    md5=hashlib.md5(self.body[addr-BASE:addr-BASE+length]).hexdigest())

    def branch(self, addr):
        op = self.word(addr)
        assert op >> 24 == 0xeb, f'not an ARM BL at {addr:#x}'
        offset = op & 0xffffff
        if offset & 0x800000:
            offset -= 0x1000000
        return addr + 8 + 4 * offset


def unique(values, description):
    if len(values) != 1:
        raise ValueError(f'{description}: expected one candidate, found {len(values)}')
    return values[0]


def run_length(start, record, predicate):
    count = 0
    while predicate(start + count * record):
        count += 1
        if count > 1024:
            raise ValueError('unbounded record run')
    assert count > 0 and not predicate(start - record)
    return count


def discover(stock):
    fw = parse(stock)
    s = Search(fw.body.decompressed)
    w = s.word
    catalog = unique([a - 12 - 18 * 20 for a in s.references(b'Firmware Update')
                      if w(a-4) & 0xffff == 0x700], 'Firmware Update catalog anchor')
    def catalog_record(a):
        return (BASE <= w(a) < catalog and (w(a+4) == 0 or BASE <= w(a+4) < catalog)
                and all(s.text(w(a+f)) is not None for f in (12, 16)))
    catalog_count = run_length(catalog, 20, catalog_record)

    screens = unique([a - 8 for a in s.references(b'SET')
                      if w(a-4) == 0x01010009 and s.text(w(a+4)) == b''], 'SET descriptor')
    def screen_record(a):
        return (BASE <= w(a) < catalog and w(a+4) >> 24 == 1
                and all(s.text(w(a+f)) is not None for f in (8, 12, 16, 20)))
    screen_count = run_length(screens, 24, screen_record)
    sd = unique([a - 8 for a in s.references(b'SD CARD')
                 if s.text(w(a+4)) == b'\x06SD Card' and screen_record(a-8)], 'SD CARD descriptor')
    assert (sd - screens) % 24 == 0

    # Beep Level is index 29 before 1.30, 31 afterwards. Find both boundaries
    # from the 64-byte records rather than importing either count from 1.42.
    beep = unique([a - 40 for a in s.references(b'Beep Level')
                   if s.text(w(a+64)) == b'Beep Level Limit'], 'consecutive Beep settings')
    def setting_record(a):
        return ((w(a) == 0 or 0x20380000 <= w(a) < 0x20600000)
                and all(s.text(w(a+f)) is not None for f in (40, 44)))
    settings = beep
    while setting_record(settings - 64):
        settings -= 64
    setting_count = run_length(settings, 64, setting_record)
    assert s.text(w(settings+40)) == b'SSB RX HPF/LPF'

    # SD CARD's list has seven rows before Save Form was introduced in 1.20.
    entries = []
    for fu in s.hits(struct.pack('<I', 3 | 18 << 16)):
        for index in range(8):
            row_list = fu - 4 * index
            for count in (7, 8):
                for entry in s.hits(struct.pack('<II', count, row_list)):
                    ids = [w(row_list+4*i) for i in range(count)]
                    if ids[:2] == [9 << 16 | 3, 8 << 16 | 3] and ids[-2:] == [22 << 16 | 3, 23 << 16 | 3]:
                        entries.append((entry, row_list, ids))
    registry, row_list, row_ids = unique(entries, 'SD CARD registry/list')

    descs = []
    for name, addr, record, count, field, icon, index_base in (
        ('catalog', catalog, 20, catalog_count, 12, False, 0),
        ('screen-title', screens, 24, screen_count, 8, False, 19),
        ('screen-label', screens, 24, screen_count, 12, True, 19),
        ('setting', settings, 64, setting_count, 40, False, 0)):
        texts = [s.text(w(addr+i*record+field)) for i in range(count)]
        assert all(t is not None for t in texts)
        if icon:
            texts = [t[1:] if t and t[0] < 32 else t for t in texts]
        # Some English OEM strings contain Shift-JIS arrow/delta glyphs. The
        # recipe accepts printable ASCII renames only and leaves those intact.
        descs.append(dict(name=name, base=hex(addr), record=record, count=count,
                          field=field, index_base=index_base, icon=icon,
                          max_length=max(map(len, texts))))
    # Titles and row labels share the renderer's width bound.
    cap = max(d['max_length'] for d in descs if d['name'].startswith('screen-'))
    for d in descs:
        if d['name'].startswith('screen-'):
            d['max_length'] = cap

    headers = []
    for width, height, pointer in ((34, 33, 0x18250000), (154, 44, 0x182504a4),
                                   (150, 21, 0x18251f74)):
        addr = unique([a-4 for a in s.hits(struct.pack('<II', width, height))
                       if w(a+12) == pointer], f'{width}x{height} XIP header')
        assert w(addr) == 8 and w(addr+12) == (width+3)//4
        headers.append(dict(addr=hex(addr), width=width, height=height, pointer=hex(pointer)))
    header_array = unique(s.hits(struct.pack('<3I', *(int(h['addr'],16) for h in headers))),
                          'three-image header pointer array')
    font2_end = CHUNK2_OFFSET - CHECKSUM_REGION_START + 4 + fw.chunk2_font.size
    assert font2_end == 0x246428
    assert not any(stock[font2_end+CHECKSUM_REGION_START:0x250000+CHECKSUM_REGION_START])
    literals = struct.unpack_from(f'<{len(s.body)//4}I',s.body)
    assert not any(0x18000000+font2_end <= p < 0x18250000 for p in literals)
    for h in headers:
        start = int(h['pointer'],16) + 4 - 0x18000000
        size = ((h['width']+3)&~3)*h['height']
        assert 0x250004 <= start < start+size <= 0x252bf0
    positions = {}
    for name, x, y in (('ring', 150, 64), ('word', 163, 99)):
        a = unique([a for a in s.hits(struct.pack('<I', 0xe3a00000 | x))
                    if w(a+8) == 0xe3a00000 | y], f'{name} position pair')
        assert w(a+4) & 0xfffff000 == 0xe1cd0000
        assert w(a+12) & 0xfffff000 == 0xe1cd0000
        positions[name+'_x'], positions[name+'_y'] = hex(a), hex(a+8)
    ring_x, word_x = int(positions['ring_x'],16), int(positions['word_x'],16)
    assert word_x == ring_x + 0x3c
    draw = s.branch(ring_x+0x38)
    assert draw == s.branch(word_x+0x30)
    assert w(ring_x+0x28) == 0xe3a02000 and w(word_x+0x20) == 0xe3a02001

    function = unique([a-8 for a in s.references(b'FUNCTION')
                       if screen_record(a-8) and s.text(w(a+4)) == b'\x02Function'], 'Function descriptor')
    beep_index = (beep-settings)//64
    function_list = unique([a for a in s.hits(struct.pack('<II',beep_index<<16|2,
                                                        (beep_index+1)<<16|2))
                            if all(w(a+4*i)&0xffff == 2 for i in range(4))], 'Function first rows')

    return dict(container_md5=hashlib.md5(stock).hexdigest(), tables=descs,
                label_checks=[s.check(int(d['base'],16), d['record']*d['count']) for d in descs],
                headers=headers[:2], positions=positions,
                logo_checks=[s.check(int(h['addr'],16),24) for h in headers[:2]] +
                            [s.check(int(a,16),4) for a in positions.values()] +
                            [s.check(header_array,12)] +
                            [dict(space='flash',addr=hex(a),length=n,
                                  md5=hashlib.md5(stock[a+CHECKSUM_REGION_START:a+CHECKSUM_REGION_START+n]).hexdigest())
                             for a,n in ((0x250004,1188),(0x2504a8,6864))],
                evidence=dict(beep_index=beep_index, sd_screen=19+(sd-screens)//24,
                              sd_registry=hex(registry), sd_list=hex(row_list),
                              sd_row_count=len(row_ids),
                              function_list=hex(function_list),
                              header_array=hex(header_array), splash_draw=hex(draw),
                              font2_end=hex(font2_end),
                              font2_size_prefix_refs=[hex(a) for a in s.hits(struct.pack('<I',0x18240000))],
                              stack_top=hex(w(BASE+0xc0))))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('stock', type=Path)
    args = ap.parse_args()
    print(json.dumps(discover(args.stock.read_bytes()), indent=2))

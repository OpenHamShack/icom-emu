"""Measure release facts from private inputs; emit only hashes, lengths and addresses.

PYTHONPATH=tools python -m fwmod.radios.ic705.discovery --firmware private/ic705/firmware
No RAM permission is inferred from another release. Emulator evidence is separate.
"""
import argparse
from collections import Counter
import copy
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import re
import struct

from .codec import IC705, BODY_BASE, HEADER, unpack, md5


def check(data, start, length, address=False, **extra):
    assert 0 <= start < start+length <= len(data)
    return {**extra, 'length': length, 'md5': md5(data[start:start+length]),
            **({'addr': hex(BODY_BASE+start)} if address else {'offset': start})}


def region_lock(body):
    # Locate the literal pointing to the image's region code. Verify its two LDR
    # consumers and the ADR consumers of the independent comparison code with
    # Capstone, rather than transferring E140's function offset to other releases.
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    cs = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    cs.detail = True
    from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_REG_PC, ARM_REG_R0
    pointers = [m.start() for m in re.finditer(re.escape(struct.pack('<I', BODY_BASE+0x40)), body)
                if m.start() % 4 == 0]
    assert len(pointers) == 1, pointers
    literal = pointers[0]
    fixed = literal-20
    loads, addresses = [], []
    for pos in range(max(0, literal-512), fixed, 4):
        instructions = list(cs.disasm(body[pos:pos+4], BODY_BASE+pos, count=1))
        if not instructions:
            continue
        ins = instructions[0]
        ops = ins.operands
        if ins.mnemonic == 'ldr' and len(ops) == 2 and ops[0].reg == ARM_REG_R0:
            mem = ops[1]
            if mem.type == ARM_OP_MEM and mem.mem.base == ARM_REG_PC and pos+8+mem.mem.disp == literal:
                loads.append(pos)
        if ins.mnemonic == 'add' and len(ops) == 3 and ops[1].reg == ARM_REG_PC and ops[2].type == ARM_OP_IMM:
            if pos+8+ops[2].imm == fixed:
                addresses.append(pos)
    assert len(loads) == len(addresses) == 2, (loads, addresses)
    assert body[0x40:0x50] != body[fixed:fixed+16]
    assert [m.start() for m in re.finditer(re.escape(body[0x40:0x50]), body)] == [0x40]
    return {'checks': [check(body, 0x40, 16, True), check(body, fixed, 16, True)],
            'pointer': {'addr': hex(BODY_BASE+literal), 'length': 4,
                        'target': hex(BODY_BASE+0x40)},
            'comparison': 'Two ARM PC-relative LDR consumers reference the image-code pointer; '
                          'two ADR consumers address the distinct fixed code. Locations measured '
                          'and disassembled independently for this release.',
            'pointer_loads': [hex(BODY_BASE+p) for p in loads],
            'fixed_address_loads': [hex(BODY_BASE+p) for p in addresses]}


def asset_placements(table, raw):
    if struct.unpack_from('<4I', raw, 0x44) == (0, 0, 0, 0):
        table['assets']['code'][1] = {
            'placement': 'factory',
            'location': 'sub CPU flash; this updater does not include a sub CPU update',
            'evidence': 'This release has zero stored and decoded aux1/aux2 lengths in its '
                        'header and an empty subcpu seal domain. Main CPU code remains in '
                        'the container; no writable sub CPU space is exposed.'}


def measure(path, entry, template):
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == entry['dat']['sha256']
    assert len(raw) == entry['dat']['size']
    codec = IC705()
    image = codec.decode(raw)
    clear, body, *_ = unpack(raw)
    matches = list(re.finditer(rb'\0(\d\.\d\d)\0', body))
    ranked = Counter(m[1].decode() for m in matches).most_common()
    assert ranked[0][0] == entry['version'] and ranked[0][1] > ranked[1][1]
    assert chr(raw[9]) == entry['region']
    assert body[0x50:0x60].rstrip(b'\0') == b'SX4075 V'+raw[4:12].rstrip(b'\0')
    lock = region_lock(body)
    output = codec.encode(raw, image)
    codec.verify(raw, output, image)  # all seals, unchanged domains and independent decoder
    table = copy.deepcopy(template)
    version = entry['version']+'-'+entry['region']
    table['firmware'] = dict(model='IC-705', version=version, container_md5=md5(raw))
    facts = table['facts']
    facts['body'] = check(body, 0, len(body), True)
    fields = [('hdr0', 4, 8), ('hdr1', 12, 8), ('subcpu', 20, 8),
              ('dvdsp', 28, 4), ('dsp0', 32, 4), ('dsp2', 36, 4), ('dsp1', 40, 4)]
    facts['header'] = check(raw, 0, HEADER,
                           fields=[check(raw, off, length, name=name) for name, off, length in fields])
    facts['build_tag'] = check(body, 0x50, 16, True, header_field='hdr0')
    facts['release_literals'] = [check(body, m.start(1), len(m[1]), True)
                                 for m in matches if m[1].decode() == entry['version']]
    facts['ej_lock'] = lock
    facts['protected_main'] = [check(clear, c['offset'], c['length'], name=c['name'])
                               for c in template['facts']['protected_main']]
    facts['stock_repack'] = {'length': len(output), 'md5': md5(output)}
    # E140's earlier marker proof remains scoped to that exact stock identity.
    if table['firmware'] != template['firmware']:
        facts.pop('free_ram', None)
        facts.pop('coverage_tables', None)
        table['regions'] = []
        table['unavailable']['free-ram'] = ('No marker sweep for this whole-file MD5 has passed on '
                                            'the build host; no RAM growth is permitted. Run the per-release '
                                            'stock/repack and encoded-marker matrix before adding a region.')
        table['assets']['coverage_tables']['location'] = 'main CPU TX/RX coverage tables; per-release destination consumers unproved'
        table['assets']['coverage_tables']['evidence'] = 'Main CPU image placement; E140 addresses and destination mappings are not transferred to this release.'
    asset_placements(table, raw)
    return table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware', type=Path, required=True)
    parser.add_argument('--tables', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--jobs', type=int, choices=range(1, 17), default=4)
    a = parser.parse_args()
    manifest = json.loads((a.firmware/'MANIFEST.json').read_text())
    template = json.loads((a.tables/'1.40-E.json').read_text())
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        pending = {pool.submit(measure, a.firmware/entry['dat']['file'], entry, template): name
                   for name, entry in sorted(manifest['releases'].items())}
        for future in as_completed(pending):
            table = future.result()
            dest = a.tables/(table['firmware']['version']+'.json')
            dest.write_text(json.dumps(table, indent=2)+'\n')
            print(pending[future], table['facts']['body']['length'], table['facts']['stock_repack'], flush=True)


if __name__ == '__main__':
    main()

"""Synthetic release derivation and per-table RAM policy; private bytes use conformance."""
import copy
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fwmod.codec import Image, Space
from fwmod.errors import RecipeError
from fwmod.radios.ic705.codec import IC705, BODY_BASE, HEADER, MAIN_SIZE, md5
from fwmod.tables import Identity, load_profile, profiles


def synthetic(region='J', shift=0):
    raw = bytearray(HEADER+MAIN_SIZE+1+1+66)
    raw[:4], raw[-2:] = b'D\0wU', b'@u'
    raw[12:20] = f'9.99-{region}00'.encode()
    struct.pack_into('<11I', raw, 0x38, MAIN_SIZE, 0xc00000, 0x3c0000,
                     0, 0, 0, 0, 1, 0x200000, 1, 1)
    body = bytearray(512)
    code, fixed, pointer, tag = [pos+shift for pos in (0x20, 0x60, 0x80, 0xa0)]
    body[code:code+16] = bytes(range(16))
    body[fixed:fixed+16] = bytes(range(16, 32))
    struct.pack_into('<I', body, pointer, BODY_BASE+code)
    body[tag:tag+16] = b'SX4075 V'+raw[12:20]
    literals = [0x160, 0x180, 0x1a0]
    for pos in literals:
        body[pos:pos+4] = b'1.27'
    def check(data, start, length, address=False):
        return dict(length=length, md5=md5(data[start:start+length]),
                    **({'addr': hex(BODY_BASE+start)} if address else {'offset': start}))
    facts = dict(header={**check(raw, 0, HEADER),
                         'fields': [{**check(raw, 12, 8), 'name': 'build'}]},
                 build_tag={**check(body, tag, 16, True), 'header_field': 'build'},
                 ej_lock=dict(checks=[check(body, code, 16, True), check(body, fixed, 16, True)],
                              pointer=dict(addr=hex(BODY_BASE+pointer), length=4,
                                           target=hex(BODY_BASE+code))),
                 release_literals=[check(body, p, 4, True) for p in literals])
    profile = SimpleNamespace(identity=Identity('IC-705', '1.27-'+region, md5(raw)),
                              codec=IC705.name, facts=facts, regions={})
    image = Image({'body': Space(body, BODY_BASE, BODY_BASE, BODY_BASE+len(body), 'main')}, [])
    return bytes(raw), image, profile


class ReleaseTests(unittest.TestCase):
    def refuses(self, code, function):
        with self.assertRaises(RecipeError) as raised:
            function()
        self.assertEqual(raised.exception.code, code)

    def test_region_header_and_image_locations_come_from_facts(self):
        for region, shift in (('J', 0), ('E', 32)):
            stock, image, profile = synthetic(region, shift)
            with patch('fwmod.tables.find_profile', return_value=profile):
                self.assertEqual(IC705().release(stock, image), '1.27-'+region)

    def test_no_table_is_unknown_and_bad_layout_is_codec(self):
        stock, image, _ = synthetic()
        with patch('fwmod.tables.find_profile', return_value=None):
            self.refuses('E_UNKNOWN_FIRMWARE', lambda: IC705().release(stock, image))
            self.refuses('E_CODEC', lambda: IC705().release(b'bad'+stock[3:], image))

    def test_model_release_and_image_cross_checks(self):
        stock, image, original = synthetic()
        for kind in ('model', 'version', 'codec', 'tag', 'code', 'fixed', 'pointer', 'literal', 'header'):
            profile, changed = copy.deepcopy(original), copy.deepcopy(image)
            data = stock
            if kind in ('model', 'version'):
                setattr(profile.identity, kind, 'wrong')
            elif kind == 'codec':
                profile.codec = 'wrong'
            elif kind == 'header':
                data = stock[:12]+b'X'+stock[13:]
            else:
                pos = {'tag': 0xa0, 'code': 0x20, 'fixed': 0x60,
                       'pointer': 0x80, 'literal': 0x160}[kind]
                changed.spaces['body'].data[pos] ^= 1
            with self.subTest(kind=kind), patch('fwmod.tables.find_profile', return_value=profile):
                self.refuses('E_CODEC', lambda: IC705().release(data, changed))

    def test_ram_permission_comes_only_from_matching_table(self):
        stock, _, profile = synthetic()
        end = BODY_BASE+512
        with patch('fwmod.tables.find_profile', return_value=profile):
            self.assertEqual(IC705().ram_end(stock, 512), end)
            profile.regions['proved'] = SimpleNamespace(space='body', kind='free-ram', end=end+4096)
            self.assertEqual(IC705().ram_end(stock, 512), end+4096)
        with patch('fwmod.tables.find_profile', return_value=None):
            self.assertEqual(IC705().ram_end(stock, 512), end)


class TableTests(unittest.TestCase):
    def test_all_release_tables_validate_without_firmware(self):
        tables = [p for p in profiles() if p.identity.model == 'IC-705']
        self.assertEqual(len(tables), 24)
        self.assertEqual(len({p.identity.as_json()['container_md5'] for p in tables}), 24)
        for profile in tables:
            self.assertEqual(set(profile.assets), {'boot_logo', 'menu_tiles', 'fonts',
                                                  'label_text', 'coverage_tables', 'code'})
            if profile.identity.version != '1.40-E':
                self.assertFalse(profile.regions)
                self.assertIn('free-ram', profile.unavailable)


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3
"""Portable IC-9700 decode-only tests; private firmware cases explicitly SKIP.

    python3 tools/fwmod/test_ic9700.py
    ICOM_FW_DIR=/path/to/private python3 tools/fwmod/test_ic9700.py

No inverse/firmware build round trip is claimed. The private decode oracle checks
the supplied stock through the full engine/table path without writing any bytes.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fwmod import engine
from fwmod.codec import Image
from fwmod.errors import RecipeError
from fwmod.radios import get_codec
from fwmod.radios.ic7300.codec import IC7300, CHUNK1_OFFSET
from fwmod.radios.ic9700.codec import (IC9700, ARM_VECTORS, MAX_LENGTH, MAIN_SHA256,
    BOOTSTRAP_SHA256, CONTAINER_MD5, CONTAINER_SHA256, autokey_decode,
    recover_autokey, lzss_decode, locate_main, version_tag)
from fwmod.tables import FEATURES, ASSETS, find_profile, load_profile, feature_status

TABLE = HERE / 'radios/ic9700/1.50.json'


def stock_path(radio, filename):
    roots = [Path(os.environ['ICOM_FW_DIR'])] if 'ICOM_FW_DIR' in os.environ else []
    roots += [HERE.parents[1] / 'private', Path('/work/icom-private/icom-emu')]
    for root in roots:
        for path in (root / radio / filename, root / filename):
            if path.is_file():
                return path
    return None


class Refusals(unittest.TestCase):
    def refuses(self, code, call):
        with self.assertRaises(RecipeError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)


class Algorithms(Refusals):
    def synthetic_autokey(self, key=43, start=56, iv=156, ambiguous=False):
        # Generated data exercises feedback recovery; it is not a firmware slice.
        plain = bytearray(1024 - start)
        plain[:8] = ARM_VECTORS
        if ambiguous:
            plain[0x80-start:0x88-start] = ARM_VECTORS
        plain[368-start:432-start] = b'\xff' * 64
        stored = bytearray(start)
        previous = iv
        for i, value in enumerate(plain):
            stored.append(value ^ ((previous + start + i - key) & 255))
            previous = value
        return bytes(stored), plain

    def test_recovery_is_not_hardwired(self):
        for key, start, iv in ((43, 56, 156), (201, 96, 19), (0, 32, 255)):
            with self.subTest(key=key, start=start, iv=iv):
                stock, plain = self.synthetic_autokey(key, start, iv)
                self.assertEqual(recover_autokey(stock), (key, start, iv, 369))
                self.assertEqual(autokey_decode(stock, start, key, iv), plain)

    def test_ambiguous_and_missing_anchors(self):
        stock, _ = self.synthetic_autokey(ambiguous=True)
        self.refuses('E_CODEC', lambda: recover_autokey(stock))
        self.refuses('E_CODEC', lambda: recover_autokey(bytes(4096)))

    def test_lzss_initial_ring_and_overlap(self):
        self.assertEqual(lzss_decode(b'\x00\x00\x0f', 18), (bytes(18), 3))
        self.assertEqual(lzss_decode(b'\x01A\xee\xff', 19), (b'A' * 19, 4))

    def test_lzss_flags_wrap_and_consumed_bound(self):
        data = bytes(range(256)) * 17
        encoded = b''.join(b'\xff' + data[i:i+8] for i in range(0, len(data), 8))
        index = (0xfee + len(data) - 4) & 4095
        encoded += bytes((0, index & 255, (index >> 4 & 240) | 15))
        expected = data + data[-4:] * 4 + data[-4:-2]
        self.assertEqual(lzss_decode(encoded + b'ignored', len(expected), end=len(encoded)),
                         (expected, len(encoded)))

    def test_allocation_and_input_bounds(self):
        for length in (0, -1, True, MAX_LENGTH + 1):
            self.refuses('E_CODEC', lambda: lzss_decode(b'\xff', length))
        for data in (b'', b'\x01', b'\x00\x00'):
            self.refuses('E_CODEC', lambda: lzss_decode(data, 1))
        self.refuses('E_CODEC', lambda: lzss_decode(b'\xffx', 1, end=1))
        self.refuses('E_CODEC', lambda: autokey_decode(b'', -1, 43, 156))
        self.refuses('E_CODEC', lambda: locate_main(bytes(65536)))
        self.refuses('E_CODEC', lambda: get_codec(stock=b''))

    def test_synthetic_7300_header_is_disjoint(self):
        stock = b'3wfU' + bytes(CHUNK1_OFFSET - 4)
        self.assertTrue(IC7300().probe(stock))
        self.assertFalse(IC9700().probe(stock))
        self.assertEqual(get_codec(stock=stock).name, IC7300.name)
        self.assertFalse(IC9700().probe(b''))

    def test_unique_model_tag_and_missing_main(self):
        tag = b'AVSX3913 V5.43-E00'
        self.assertEqual(version_tag(tag + b'\0'), tag)
        self.refuses('E_CODEC', lambda: version_tag(b'AVSX9999 V5.43-E00'))
        self.refuses('E_CODEC', lambda: version_tag((tag + b'\0') * 10000))
        self.refuses('E_CODEC', lambda: IC9700().release(b'', Image({}, [])))


class Tables(Refusals):
    def setUp(self):
        self.raw = json.loads(TABLE.read_text())

    def load(self, table):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'table.json'
            path.write_text(json.dumps(table))
            return load_profile(path)

    def test_valid_and_informative_facts(self):
        profile = self.load(self.raw)
        self.assertEqual(profile.features, {})
        self.assertEqual(profile.regions, {})
        self.raw['facts'] = {'main_length': MAX_LENGTH + 1, 'not_write_permission': True}
        self.load(self.raw)
        for name in FEATURES:
            status = feature_status(profile, name)
            self.assertEqual((status['status'], status['code']), ('unavailable', 'E_NO_TABLE'))
            self.assertTrue(status['reason'])

    def test_missing_required_and_unknown_fields(self):
        for key in self.raw:
            with self.subTest(missing=key):
                table = copy.deepcopy(self.raw)
                del table[key]
                self.refuses('E_TABLE', lambda: self.load(table))
        self.raw['typo'] = 'unsupported'
        self.refuses('E_TABLE', lambda: self.load(self.raw))

    def test_identity_and_top_level_types(self):
        for path, value in ((['fwmod_table'], True), (['fwmod_table'], 2),
                            (['firmware', 'model'], 'IC-7300'),
                            (['firmware', 'version'], ''),
                            (['firmware', 'container_md5'], 'F' * 32),
                            (['firmware', 'container_md5'], 12),
                            (['firmware', 'extra'], 'bad'),
                            (['facts'], []), (['regions'], {}), (['regions'], ''),
                            (['features'], []), (['assets'], []),
                            (['unavailable'], []), (['unavailable', 'logo'], 12),
                            (['unavailable', 'logo'], ' '),
                            (['unavailable', 'extra'], 'bad')):
            with self.subTest(path=path, value=value):
                table = copy.deepcopy(self.raw)
                node = table
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value
                self.refuses('E_TABLE', lambda: self.load(table))

    def test_duplicate_ids_bad_hex_and_unproved_regions(self):
        region = dict(id='test', space='main', kind='padding', start='0x0',
                      end='0x10', evidence='Synthetic schema test only')
        for regions in ([region, region], [dict(region, start='0X0')],
                        [dict(region, end='0x0')], [dict(region, evidence='')],
                        [dict(region, unknown=True)], [region]):
            with self.subTest(regions=regions):
                self.raw['regions'] = regions
                self.refuses('E_TABLE', lambda: self.load(self.raw))

    def test_duplicate_stock_md5(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name in ('a', 'b'):
                directory = root / name
                directory.mkdir()
                (directory / '1.50.json').write_text(json.dumps(self.raw))
            self.refuses('E_TABLE', lambda: find_profile(CONTAINER_MD5, root))

    def test_asset_schema_and_domain(self):
        good = self.raw['assets']['boot_logo']
        for bad in ([], {}, dict(good, placement='unknown'), dict(good, location=''),
                    dict(good, evidence=[]), dict(good, domain='invented'),
                    dict(good, space='main'), dict(good, extra='bad'),
                    {key: value for key, value in good.items() if key != 'domain'}):
            with self.subTest(asset=bad):
                table = copy.deepcopy(self.raw)
                table['assets']['boot_logo'] = bad
                self.refuses('E_TABLE', lambda: self.load(table))
        for name in ASSETS:
            table = copy.deepcopy(self.raw)
            del table['assets'][name]
            self.refuses('E_TABLE', lambda: self.load(table))

    def test_no_feature_strategy_can_be_enabled(self):
        for name in FEATURES:
            with self.subTest(feature=name):
                table = copy.deepcopy(self.raw)
                table['features'][name] = dict(strategy='unproved', asset_classes=['code'],
                                               evidence='Synthetic test only')
                del table['unavailable'][name]
                self.refuses('E_TABLE', lambda: self.load(table))

    def test_factory_priority_and_list_placements(self):
        self.raw['assets']['boot_logo'] = [dict(placement='factory',
            location='Synthetic factory flash', evidence='Schema test only')]
        profile = self.load(self.raw)
        status = feature_status(profile, 'logo')
        self.assertEqual(status['code'], 'E_ASSET_NOT_IN_CONTAINER')
        self.assertIn('Synthetic factory flash', status['reason'])

    def test_build_paths_refuse_even_without_stock(self):
        codec = IC9700()
        profile = self.load(self.raw)
        for name in (*FEATURES, 'unknown'):
            self.refuses('E_NO_TABLE', lambda: codec.generate(name, b'', None, profile, {}, {}))
        for call in (lambda: codec.encode(b'', None), lambda: codec.verify(b'', b'', None),
                     lambda: codec.budget(b'', b'', None)):
            self.assertIn('inverse encoder unproven', self.refuses('E_CODEC', call))


class Private9700(Refusals):
    @classmethod
    def setUpClass(cls):
        path = stock_path('ic9700', '9700E150.dat')
        if path is None:
            raise unittest.SkipTest('private IC-9700 E1.50 stock absent')
        cls.stock = path.read_bytes()
        cls.build = engine.Build(cls.stock)
        cls.codec = cls.build.codec

    def test_decode_oracles_and_identity(self):
        image = self.build.image
        self.assertEqual(self.build.identity.as_json(),
                         dict(model='IC-9700', version='1.50', container_md5=CONTAINER_MD5))
        main = image.metadata['main']
        self.assertEqual(main[:8], ARM_VECTORS)
        self.assertIn(b'AVSX3913 V5.43-E00', main)
        self.assertEqual(len(main), 4215604)
        self.assertEqual(hashlib.sha256(main).hexdigest(), MAIN_SHA256)
        self.assertEqual(hashlib.sha256(self.stock).hexdigest(), CONTAINER_SHA256)
        self.assertEqual(image.metadata['bootstrap_sha256'], BOOTSTRAP_SHA256)
        self.assertEqual([image.metadata[key] for key in
                          ('key', 'start', 'iv', 'padding_ramp', 'stream_offset', 'bytes_consumed')],
                         [43, 56, 156, 369, 65544, 2180593])
        self.assertEqual(image.metadata['entry'], 0x20005020)
        self.assertEqual(image.metadata['load_address'], 0x20005000)
        self.assertEqual(image.spaces, {})
        self.assertEqual(len(image.domains), 1)
        self.assertFalse(image.domains[0].editable)
        self.assertEqual(len(image.metadata['preserved_components']), 5)
        self.assertTrue(all(c['opaque'] for c in image.metadata['preserved_components'].values()))

    def test_probe_and_registration(self):
        self.assertTrue(self.codec.probe(self.stock))
        self.assertFalse(IC7300().probe(self.stock))
        self.assertEqual(get_codec(stock=self.stock).name, self.codec.name)

    def test_capabilities_and_generators(self):
        result = self.codec.capabilities(self.stock)
        self.assertEqual(set(result), set(FEATURES))
        for name, status in result.items():
            self.assertEqual((status['status'], status['code']), ('unavailable', 'E_NO_TABLE'))
            self.assertTrue(status['reason'])
            self.refuses('E_NO_TABLE', lambda: self.codec.generate(name, self.stock,
                self.build.image, self.build.profile, self.build.identity.as_json(), {}))

    def test_wrong_model_release_and_digest_tables(self):
        for field, value, code in (('model', 'IC-7300', 'E_WRONG_RADIO'),
                                   ('version', '1.49', 'E_WRONG_RELEASE'),
                                   ('container_md5', '0' * 32, 'E_MD5_MISMATCH')):
            with self.subTest(field=field):
                profile = copy.deepcopy(self.build.profile)
                setattr(profile.identity, field, value)
                self.refuses(code, lambda: engine.Build(self.stock, profile))
                self.refuses('E_TABLE', lambda: self.codec.validate_table(profile, self.build.image))

    def test_wrong_model_release_and_digest_recipes(self):
        for field, value, code in (('model', 'IC-7300', 'E_WRONG_RADIO'),
                                   ('version', '1.49', 'E_WRONG_RELEASE'),
                                   ('container_md5', '0' * 32, 'E_WRONG_RELEASE')):
            identity = dict(self.build.identity.as_json(), **{field: value})
            recipe = dict(fwmod=1, id='refusal', title='Test', summary='Test',
                restricted=False, default='off', warnings=[], firmware=[identity],
                ops=[dict(op='replace_bytes', space='main', addr='0x20005000', expect='00', new='01')])
            self.refuses(code, lambda: self.build.apply(engine.load_recipe(engine.recipe_bytes(recipe))))
        self.assertEqual(self.build.changes, [])

    def test_corrupt_opaque_bytes_and_truncation(self):
        corrupt = bytearray(self.stock)
        corrupt[-1] ^= 1
        self.refuses('E_MD5_MISMATCH', lambda: self.codec.decode(corrupt))
        self.refuses('E_CODEC', lambda: self.codec.decode(self.stock[:65536]))

    def test_main_digest_independently_checked(self):
        # Preserve layout, vectors and model tag to reach the main digest check.
        body, main, tag, layout = self.codec._unpack(self.stock)
        damaged = bytearray(main)
        damaged[-1] ^= 1
        with patch.object(self.codec, '_unpack', return_value=(body, bytes(damaged), tag, layout)):
            self.refuses('E_MD5_MISMATCH', lambda: self.codec.decode(self.stock))

    def test_release_rechecks_model_and_exact_identity(self):
        image = copy.copy(self.build.image)
        image.metadata = dict(image.metadata, model='IC-7300')
        self.refuses('E_CODEC', lambda: self.codec.release(self.stock, image))
        self.refuses('E_UNKNOWN_FIRMWARE', lambda: self.codec.release(b'unknown', self.build.image))

    def test_no_writes_and_no_build(self):
        recipe = dict(fwmod=1, id='no-write', title='Test', summary='Test', restricted=False,
            default='off', warnings=[], firmware=[self.build.identity.as_json()],
            ops=[dict(op='replace_bytes', space='main', addr='0x20005000', expect='00', new='01')])
        self.refuses('E_BOUNDS', lambda: self.build.apply(engine.load_recipe(engine.recipe_bytes(recipe))))
        self.assertEqual(self.build.changes, [])
        self.refuses('E_CODEC', self.build.seal)
        self.assertEqual(engine.stock_copy(self.stock), self.stock)


class PrivateDisjointness(Refusals):
    def test_ic7300_registration_unchanged(self):
        path = stock_path('ic7300', '7300_142.dat')
        if path is None:
            self.skipTest('private IC-7300 1.42 stock absent')
        stock = path.read_bytes()
        self.assertFalse(IC9700().probe(stock))
        self.assertEqual(get_codec(stock=stock).name, IC7300.name)
        self.assertEqual(engine.identify(stock).as_json(), dict(model='IC-7300', version='1.42',
            container_md5='ea3684aab258ad2fe72318f71e0a1977'))

    def test_ic7610_disjoint(self):
        path = stock_path('ic7610', 'v145/7610_145.dat')
        if path is None:
            self.skipTest('private IC-7610 1.45 stock absent')
        self.assertFalse(IC9700().probe(path.read_bytes()))


if __name__ == '__main__':
    unittest.main(verbosity=2)

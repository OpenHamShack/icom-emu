#!/usr/bin/env python3
"""Check discovery, wrong-stock refusal and the FUNCTION graph using private stocks.

  emu/.venv/bin/python3 sdk/tools/test_loader_profiles.py

No firmware or screenshots are saved. The expensive container/recipe builds are
covered separately by tools/fwmod/test_fwmod.py and test_sdk_emu.sh.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'loader'))
from fw_release import Profile, RELEASES
from find_menu_tables import BASE, Image, load
from find_loader_hooks import Anchors, COMMANDS, profile


class Profiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {v: Profile(v) for v in RELEASES}
        cls.stocks = {v: p.stock.read_bytes() for v, p in cls.profiles.items()}
        cls.bodies = {v: load(p.stock) for v, p in cls.profiles.items()}

    def test_discovery_reproduces_every_address_and_anchor(self):
        seed = self.profiles['1.42'].data
        for v, p in self.profiles.items():
            with self.subTest(release=v):
                self.assertEqual(profile(self.bodies['1.42'], self.bodies[v], self.stocks[v], seed), p.data)

    def test_identity_rejects_cross_release_and_changed_stock(self):
        for v, p in self.profiles.items():
            p.validate(self.stocks[v], self.bodies[v])
            for other in RELEASES:
                if v != other:
                    with self.assertRaisesRegex(ValueError, 'not stock'):
                        p.validate(self.stocks[other], self.bodies[other])
            damaged = bytearray(self.stocks[v]); damaged[-1] ^= 1
            with self.assertRaisesRegex(ValueError, 'not stock'):
                p.validate(damaged, self.bodies[v])

    def test_explicit_selection_overrides_environment(self):
        with patch.dict(os.environ, {'HB_FW': '1.40'}):
            self.assertEqual(Profile().version, '1.40')
            self.assertEqual(Profile('1.41').version, '1.41')
        with self.assertRaisesRegex(ValueError, 'unsupported'):
            Profile('1.30')

    def test_function_graph_and_patch_boundaries(self):
        for v, p in self.profiles.items():
            a = p.addr; img = Image(self.bodies[v])
            with self.subTest(release=v):
                self.assertEqual(img.word(a('FUNCTION_ZONE_ENTRY')), a('FUNCTION_ZONE_LIST'))
                self.assertEqual(img.word(a('FUNCTION_ZONE_ENTRY') + 4), 11)
                for i, cmd in enumerate(COMMANDS):
                    self.assertEqual(img.word(a('COMMAND_TABLE') + 8 * cmd), cmd)
                    self.assertEqual(img.word(a('COMMAND_TABLE') + 8 * cmd + 4), a(f'FUNCTION_HANDLERS_{i}'))
                for i in range(11):
                    rect = a(f'FUNCTION_ZONE_RECTS_{i}')
                    self.assertEqual(img.word(a('FUNCTION_ZONE_LIST') + 4 * i), rect)
                    self.assertEqual(struct.unpack_from('<H', img.d, rect - BASE)[0], 0xf5 + i)
                for zone in (0x16e, 0x171):
                    self.assertLess(a('ZONE_COMMAND_TABLE') + 4 * zone, a('ZONE_COMMAND_END'))
                    self.assertEqual(img.word(a('ZONE_COMMAND_TABLE') + 4 * zone), 0)
                self.assertEqual(a('fw_function_zone_count'), a('FUNCTION_ZONE_ENTRY') + 4)
                self.assertLessEqual(a('NEW_LABEL_ADDR') + len(b'Homebrew Apps\0'), a('GAP_END'))
                for suffix, kind in [('OK', 1), ('ARM', 2)]:
                    item, record = p.value('FW_DIALOG_ITEM_' + suffix), p.value('FW_DIALOG_RECORD_' + suffix)
                    off = a('fw_dialog_items') - BASE + item * 16
                    self.assertEqual(img.d[off], kind)
                    self.assertEqual(img.d[off + 6], record)
                for name in ('IDLE_CALL_SITE','INPUT_CALL_SITE','AUDIO_CALL_SITE','TXR_CALL_SITE',
                             'MENU_DRAW_CALL_SITE','FUNCTION_DRAW_CALL_SITE'):
                    self.assertTrue(img.is_bl(a(name)), name)

    def test_ambiguous_code_anchor_is_refused(self):
        body = self.bodies['1.42']
        # Duplicating executable code provides two exact witnesses. The finder must
        # refuse instead of choosing the first or using a release address delta.
        anchors = Anchors(body, body + body)
        with self.assertRaisesRegex(LookupError, 'no unique'):
            anchors.code(self.profiles['1.42'].addr('fw_civ_tx_pump'))


if __name__ == '__main__':
    unittest.main(verbosity=2)

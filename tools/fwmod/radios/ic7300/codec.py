"""Plain LZSS main CPU, raw font/logo slots, preserved sealed DSP domains."""
import hashlib
import re
import struct
from ...codec import Image, Space, SealDomain
from ...errors import RecipeError
from icom_fw.container import (BODY_LENGTH_OFFSET, BODY_OFFSET, CHECKSUM_LEN,
    CHECKSUM_REGION_START, CHUNK1_OFFSET, SIZE_TABLE_OFFSET, pack, parse)
from icom_fw.lzss import decompress

BODY_BASE = 0x20005000
FLASH_EDIT_START = CHUNK1_OFFSET - CHECKSUM_REGION_START
BODY_SLOT = CHUNK1_OFFSET - BODY_OFFSET
FLASH_SLOT = 0x3f0000
BASE_LOADER = 0x10000
MAX_BODY_END = 0x20800000
VERSION_RE = re.compile(rb'IC-7300 Ver\x00(\d+\.\d+)')

class IC7300:
    name = 'ic7300-lzss-v1'
    model = 'IC-7300'

    def profile(self, stock):
        from ...gen_profile import profile
        return profile(stock)

    def emulator_check(self, args):
        from ...emu_check import main
        return main(args)

    def validate_table(self, profile, image=None):
        from .validation import validate_table
        validate_table(profile, image)

    def generate(self, feature, stock, image, profile, identity, params, stock_path=None):
        from ...tables import require_feature
        require_feature(identity, feature)
        from ... import gen_region, gen_labels, gen_logo, gen_loader
        body = bytes(image.spaces['body'].data)
        regions = profile.regions
        if feature == 'region':
            return gen_region.region_recipe(body, identity, params['region'])
        if feature == 'gc-tx':
            return gen_region.gc_tx_recipe(body, identity)
        if feature == 'labels':
            return gen_labels.labels_recipe(body, identity, regions, {}, params['renames'],
                                            params.get('allow_tx_related', False))
        if feature == 'logo':
            w, h, rows = gen_logo.mask_from_rgba(params['width'], params['height'], params['rgba'],
                params.get('target_h',44), params.get('max_w',440), params.get('invert',False))
            return gen_logo.logo_recipe(stock, body, identity, regions, w, h, rows,
                params.get('keep_ring',True), params.get('pos'), params.get('name','logo'))
        if feature == 'loader':
            return gen_loader.loader_recipe(stock, stock_path, identity, regions,
                params.get('sd_row',True), params.get('apps_tile',True))
        raise RecipeError(f'no generator for {feature}', 'E_NO_TABLE')

    def probe(self, stock):
        return stock[:4] == b'3wfU' and len(stock) >= CHUNK1_OFFSET

    def decode(self, stock):
        try:
            if not self.probe(stock) or len(stock) < CHUNK1_OFFSET:
                raise ValueError('missing header or truncated container')
            size1 = struct.unpack_from('<I', stock, SIZE_TABLE_OFFSET)[0]
            end = CHECKSUM_REGION_START + size1
            n = struct.unpack_from('<I', stock, BODY_LENGTH_OFFSET)[0]
            if not CHUNK1_OFFSET <= end <= len(stock)-16 or not 0 < n <= MAX_BODY_END-BODY_BASE:
                raise ValueError('invalid size table or body length')
            domains = [SealDomain('main', CHECKSUM_REGION_START, end, end, editable=True)]
            sizes = struct.unpack_from('<7I', stock, SIZE_TABLE_OFFSET)
            offset = end + 16
            for i, length in enumerate(sizes[1::2]):
                if offset + length + 16 > len(stock):
                    raise ValueError('truncated sealed component')
                domains.append(SealDomain(f'dsp{i}', offset, offset + length, offset + length))
                offset += length + 16
            for d in domains:
                digest = hashlib.md5(stock[d.start:d.end]).digest()
                if stock[d.digest_offset:d.digest_offset+16] != digest:
                    raise RecipeError(f'{d.name}: stock MD5 does not match', 'E_MD5_MISMATCH')
            body = decompress(stock[:CHUNK1_OFFSET], n, start=BODY_OFFSET).data
            return Image({'body': Space(bytearray(body), BODY_BASE, BODY_BASE, MAX_BODY_END, 'main', True),
                          'flash': Space(bytearray(stock[CHECKSUM_REGION_START:end]), 0,
                                         FLASH_EDIT_START, size1, 'main')}, domains,
                         {'size1': size1, 'stock_body_len': len(body)})
        except (ValueError, IndexError, struct.error) as e:
            if isinstance(e, RecipeError): raise
            raise RecipeError(f'invalid container: {e}', 'E_CODEC') from None

    def release(self, stock, image):
        m = VERSION_RE.search(image.spaces['body'].data)
        if not m:
            raise RecipeError('no IC-7300 version literal in the body', 'E_CODEC')
        version = m.group(1).decode()
        return version

    def encode(self, stock, image):
        body, flash = image.spaces['body'], image.spaces['flash']
        if body.base + len(body.data) > body.limit:
            raise RecipeError('body exceeds RAM limit', 'E_BUDGET')
        try:
            return pack(stock, bytes(body.data), {CHECKSUM_REGION_START + FLASH_EDIT_START:
                                                bytes(flash.data[FLASH_EDIT_START:])})
        except ValueError as e:
            raise RecipeError(str(e), 'E_BUDGET') from None

    def verify(self, stock, output, image):
        decoded = self.decode(output)
        if any(decoded.spaces[k].data != s.data for k, s in image.spaces.items() if k == 'body'):
            raise RecipeError('packed body differs from plan', 'E_INTERNAL')
        if decoded.spaces['flash'].data[FLASH_EDIT_START:] != image.spaces['flash'].data[FLASH_EDIT_START:]:
            raise RecipeError('raw assets differ from plan', 'E_INTERNAL')
        end = CHECKSUM_REGION_START + image.metadata['size1'] + CHECKSUM_LEN
        if len(output) != len(stock) or output[:BODY_LENGTH_OFFSET] != stock[:BODY_LENGTH_OFFSET] or output[end:] != stock[end:]:
            raise RecipeError('bytes outside editable domains changed', 'E_INTERNAL')

    def budget(self, stock, output, image):
        n = struct.unpack_from('<I', output, BODY_LENGTH_OFFSET)[0]
        compressed = decompress(output[:CHUNK1_OFFSET], n, start=BODY_OFFSET).consumed
        size1 = image.metadata['size1']
        return {'body_slot': {'used': compressed, 'capacity': BODY_SLOT, 'free': BODY_SLOT-compressed},
                'flash_slot': {'used': size1-BASE_LOADER, 'capacity': FLASH_SLOT,
                               'free': FLASH_SLOT-(size1-BASE_LOADER),
                               'note': 'the blob is a fixed size1 bytes whatever the recipes do; the body slot above is what can fill'},
                'body_ram': {'end': hex(BODY_BASE+len(image.spaces['body'].data)), 'limit': hex(MAX_BODY_END),
                             'stock_end': hex(BODY_BASE+image.metadata['stock_body_len'])}}

    def summary(self, output, image):
        end = CHECKSUM_REGION_START + image.metadata['size1']
        body = bytes(image.spaces['body'].data)
        return {'body_md5': hashlib.md5(body).hexdigest(), 'body_length': len(body),
                'update_md5': output[end:end+16].hex()}

"""IC-705 inverse codec. Only the decompressed main CPU image is writable.

Feedback and independent LZSS validation use SQ6EMM's vendored MIT decoder;
see machines/ic705/tools/byof/LICENSE (Copyright 2026 Dawid SQ6EMM).
No patch JSON or private patcher is used. Container seals cover stored bytes.
"""
from collections import Counter
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import struct
import sys

from ...codec import Image, Space, SealDomain
from ...errors import RecipeError
from icom_fw.lzss import compress, decompress

# This is the already-vendored MIT decoder, never ICOM_RZA1_DECODE/private code.
BYOF = Path(__file__).resolve().parents[4] / 'machines/ic705/tools/byof'
sys.path.insert(0, str(BYOF))
from ic705_decode import feedback_decode, feedback_encode, feedback_reverse, lzss_decode

HEADER = 0x64
MAIN_SIZE = 0x9c0000
STREAM_HEADER = 0x10000
STREAM = 0x10008
AUX = 0x262000
BODY_BASE = 0x20005000  # Bootstrap loader; build_flash.py and byof/ic705_decode.py.
RAM_START, RAM_END = 0x2036a000, 0x2037f000  # E140 marker candidate; permission is per table.
SLOT = AUX - STREAM
MAX_BODY = 0x800000 - 0x5000  # Absolute allocation bound, not permission to grow.


def md5(data):
    return hashlib.md5(data).hexdigest()


def layout(raw):
    if len(raw) < HEADER or raw[:4] != b'D\0wU':
        raise RecipeError('not an IC-705 container', 'E_CODEC')
    sizes = struct.unpack_from('<11I', raw, 0x38)
    main, constant, constant_size, a, an, b, bn, d, dn, w, wn = sizes
    if (main, constant, constant_size) != (MAIN_SIZE, 0xc00000, 0x3c0000):
        raise RecipeError('unexpected IC-705 main/constant layout', 'E_CODEC')
    if not ((a == b == an == bn == 0) or
            (0 < a <= 0x10000 and an == 0x380 and 0 < b <= 0x20000 and bn == 0x10000)):
        raise RecipeError('invalid sub-CPU lengths', 'E_CODEC')
    if not (0 < d <= 0x400000 and dn == 0x200000 and
            0 < w <= 0x800000 and 0 < wn <= 0x800000):
        raise RecipeError('invalid FPGA/WLAN lengths', 'E_CODEC')
    if len(raw) != HEADER + main + a + b + d + w + 66 or raw[-2:] != b'@u':
        raise RecipeError('truncated container or invalid footer', 'E_CODEC')
    domains = []
    pos = HEADER
    for name, n in [('main', main), ('subcpu', a+b), ('dsp', d), ('wlan', w)]:
        domains.append(SealDomain(name, pos, pos+n, pos+n, editable=name == 'main'))
        pos += n + 16
    return sizes, tuple(domains)


def checked_lzss(stream, length, tail=False):
    if not 0 < length <= max(MAX_BODY, 0x800000):
        raise ValueError('unreasonable decompressed length')
    result = decompress(stream, length)
    unused = stream[result.consumed:]
    if unused and not (tail and len(unused) <= 3 and unused == b'\xff' * len(unused)):
        raise ValueError('unconsumed LZSS bytes')
    return result


@lru_cache(maxsize=2)
def unpack(raw):
    """Cache immutable validated bytes; decode always returns fresh mutable spaces."""
    sizes, domains = layout(raw)
    for domain in domains:
        digest = (bytes(16) if domain.start == domain.end else
                  hashlib.md5(raw[domain.start:domain.end]).digest())
        if raw[domain.digest_offset:domain.digest_offset+16] != digest:
            raise RecipeError(f'{domain.name}: stock seal differs', 'E_MD5_MISMATCH')
    try:
        bootstrap, iv = feedback_reverse(raw[HEADER:HEADER+0x10000], HEADER)
        clear, _ = feedback_decode(raw[HEADER:HEADER+MAIN_SIZE], HEADER, iv)
        if clear[:0x10000] != bootstrap or clear[:8] != bytes.fromhex('18f09fe518f09fe5'):
            raise ValueError('bootstrap vectors/feedback mismatch')
        csize, length = struct.unpack_from('<II', clear, STREAM_HEADER)
        if not 0 < csize <= SLOT or not 0 < length <= MAX_BODY:
            raise ValueError('main stream exceeds its slot or RAM allocation bound')
        result = checked_lzss(clear[STREAM:STREAM+csize], length, tail=True)
        # Tail domains share feedback within aux1+aux2 and restart at each seal.
        a, an, b, bn, d, dn, w, wn = sizes[3:]
        targets = {'subcpu': ((a, an), (b, bn)), 'dsp': ((d, dn),), 'wlan': ((w, wn),)}
        if a and struct.unpack_from('<4I', clear, AUX) != (a, an, b, bn):
            raise ValueError('embedded sub-CPU lengths differ')
        for domain in domains[1:]:
            if domain.start == domain.end:
                continue
            cipher = raw[domain.start:domain.end]
            previous = ((cipher[0] ^ 255) - 0x4b) & 255
            decoded, _ = feedback_decode(cipher, HEADER, previous)
            pos = 0
            for index, (stored, target) in enumerate(targets[domain.name]):
                stream = decoded[pos:pos+stored]
                checked_lzss(stream, target)
                if domain.name == 'subcpu':
                    at = (0x262010, 0x263000)[index]
                    if clear[at:at+stored] != stream:
                        raise ValueError('embedded sub-CPU differs from sealed tail')
                pos += stored
        return clear, result.data, iv, domains, csize, result.consumed
    except (ValueError, IndexError, struct.error) as e:
        raise RecipeError(f'invalid IC-705 transform: {e}', 'E_CODEC') from None


@lru_cache(maxsize=2)
def packed(body):
    stream = compress(body)
    return stream + b'\xff' * (-len(stream) % 4)


class IC705:
    name = 'ic705-feedback-lzss-v1'
    model = 'IC-705'

    def probe(self, stock):
        try:
            layout(stock)
            return True
        except (RecipeError, struct.error, TypeError):
            return False

    def decode(self, stock):
        clear, body, iv, domains, csize, consumed = unpack(stock)
        limit = self.ram_end(stock, len(body))
        # No writable aliases for graphics or fonts. Only the table's marker-proved
        # free-ram region can extend this space through the engine.
        return Image({'body': Space(bytearray(body), BODY_BASE, BODY_BASE,
                                    limit, 'main', grow=limit > BODY_BASE+len(body))}, list(domains),
                     {'stock_body_len': len(body), 'compressed_length': csize,
                      'consumed': consumed, 'header_md5': md5(stock[:HEADER])})

    def ram_end(self, stock, body_length):
        from ...tables import find_profile
        profile = find_profile(md5(stock))
        regions = profile.regions.values() if profile and profile.codec == self.name else ()
        return max([BODY_BASE+body_length, *(r.end for r in regions
                    if r.space == 'body' and r.kind == 'free-ram')])

    def release(self, stock, image):
        from ...tables import find_profile, hexint
        layout(stock)  # A different model/layout is never an unknown 705 release.
        profile = find_profile(md5(stock))
        if profile is None:
            raise RecipeError('no IC-705 release table for this whole-file MD5',
                              'E_UNKNOWN_FIRMWARE')
        if profile.identity.model != self.model or profile.codec != self.name:
            raise RecipeError('stock table model/layout differs from IC-705', 'E_CODEC')
        if set(image.spaces) != {'body'} or image.spaces['body'].base != BODY_BASE:
            raise RecipeError('IC-705 main image layout differs', 'E_CODEC')
        body = bytes(image.spaces['body'].data)
        facts = profile.facts
        def evidence(data, check, address=False):
            start = hexint(check['addr'])-BODY_BASE if address else check['offset']
            end = start+check['length']
            if not 0 <= start < end <= len(data) or md5(data[start:end]) != check['md5']:
                raise RecipeError('IC-705 release evidence differs from stock table', 'E_CODEC')
            return data[start:end]
        evidence(stock, facts['header'])
        fields = {field['name']: evidence(stock, field) for field in facts['header']['fields']}
        build = fields[facts['build_tag']['header_field']]
        tag = evidence(body, facts['build_tag'], True)
        match = re.fullmatch(rb'\d\.\d\d-([EJ])00\0*', build)
        if match is None or tag.rstrip(b'\0') != b'SX4075 V'+build.rstrip(b'\0'):
            raise RecipeError('IC-705 build tag disagrees with header', 'E_CODEC')
        # Region-code values and the comparison location are release facts.
        lock = facts['ej_lock']
        code, fixed = [evidence(body, check, True) for check in lock['checks']]
        hits = [m.start() for m in re.finditer(re.escape(code), body)]
        pointer = lock['pointer']
        at = hexint(pointer['addr'])-BODY_BASE
        if (code == fixed or hits != [hexint(lock['checks'][0]['addr'])-BODY_BASE] or
                not 0 <= at <= len(body)-4 or
                struct.unpack_from('<I', body, at)[0] != hexint(pointer['target'])):
            raise RecipeError('IC-705 E/J lock or independent comparison code differs', 'E_CODEC')
        versions = Counter(m.group(1).decode() for m in re.finditer(rb'\0(\d\.\d\d)\0', body))
        ranked = versions.most_common()
        if not ranked or ranked[0][1] < 2 or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
            raise RecipeError('no unique IC-705 release literal', 'E_CODEC')
        version = ranked[0][0] + '-' + match[1].decode()
        for check in facts['release_literals']:
            if evidence(body, check, True).decode() != ranked[0][0]:
                raise RecipeError('IC-705 release literals disagree', 'E_CODEC')
        if version != profile.identity.version:
            raise RecipeError('IC-705 derived release disagrees with stock table', 'E_CODEC')
        return version

    def validate_table(self, profile, image=None):
        from .validation import validate_table
        validate_table(profile, image)

    def emulator_check(self, args):
        from .emulator import main
        return main(args)

    def generate(self, feature, stock, image, profile, identity, params, stock_path=None):
        from ...tables import require_feature
        require_feature(identity, feature)
        raise RecipeError(f'no proved IC-705 generator for {feature}', 'E_NO_TABLE')

    def encode(self, stock, image):
        clear, original, iv, domains, _, _ = unpack(stock)
        if set(image.spaces) != {'body'}:
            raise RecipeError('unexpected IC-705 writable space', 'E_BOUNDS')
        body = bytes(image.spaces['body'].data)
        if not 0 < len(body) <= self.ram_end(stock, len(original))-BODY_BASE:
            raise RecipeError('main image exceeds proved RAM extent', 'E_BUDGET')
        stream = packed(body)
        if len(stream) > SLOT:
            raise RecipeError('main LZSS exceeds slot before embedded sub CPU', 'E_BUDGET')
        planned = bytearray(clear)
        struct.pack_into('<II', planned, STREAM_HEADER, len(stream), len(body))
        planned[STREAM:STREAM+len(stream)] = stream
        encoded, _ = feedback_encode(planned, HEADER, iv)
        output = bytearray(stock)
        main = domains[0]
        output[main.start:main.end] = encoded
        output[main.digest_offset:main.digest_offset+16] = hashlib.md5(encoded).digest()
        return bytes(output)

    def verify(self, stock, output, image):
        decoded = self.decode(output)  # Independently parses and checks all four seals.
        clear, _, _, domains, _, _ = unpack(stock)
        got, _, _, _, csize, _ = unpack(output)
        end = STREAM+csize
        if (decoded.spaces['body'].data != image.spaces['body'].data or
                len(output) != len(stock) or output[:HEADER] != stock[:HEADER] or
                output[HEADER:HEADER+0x10000] != stock[HEADER:HEADER+0x10000] or
                output[domains[0].end+16:] != stock[domains[0].end+16:] or
                got[:STREAM_HEADER] != clear[:STREAM_HEADER] or got[end:] != clear[end:]):
            raise RecipeError('IC-705 output differs from plan/protected stock', 'E_INTERNAL')
        # A second implementation validates our encoder's inverse, not just its MD5.
        independent, _ = lzss_decode(got[STREAM:end], len(image.spaces['body'].data))
        if independent != bytes(image.spaces['body'].data):
            raise RecipeError('independent main decoder differs', 'E_INTERNAL')

    def budget(self, stock, output, image):
        _, body, _, _, csize, _ = unpack(output)
        capacity = self.ram_end(stock, len(unpack(stock)[1]))-BODY_BASE
        if csize > SLOT or len(body) > capacity:
            raise RecipeError('IC-705 budget exceeded', 'E_BUDGET')
        return {'body_slot': {'used': csize, 'capacity': SLOT, 'free': SLOT-csize},
                'body_ram': {'used': len(body), 'capacity': capacity, 'free': capacity-len(body)}}

    def summary(self, output, image):
        _, body, _, domains, _, _ = unpack(output)
        return {'body_md5': md5(body), 'body_length': len(body),
                'seals': {d.name: {'offset': d.digest_offset,
                                  'md5': output[d.digest_offset:d.digest_offset+16].hex()}
                          for d in domains}}

"""Read-only Icom RZ/A1 autokey + Okumura LZSS, written from the task spec.

The public Icom RZ/A1 scheme is also described by SQ6EMM's MIT decoder;
no SQ6EMM source is used here. An inverse encoder and the embedded component
seals remain unproven. Exact whole-file hashes authenticate *all* bytes instead.
"""
import hashlib
import re
import struct

from ...codec import Image, SealDomain
from ...errors import RecipeError

ARM_VECTORS = bytes.fromhex('18f09fe518f09fe5')
BOOTSTRAP_LENGTH = 0x10000
MAX_LENGTH = 64 * 1024 * 1024
LOAD_ADDRESS = 0x20005000
ENTRY = 0x20005020
CONTAINER_MD5 = '6f04fd2248ba39254ed01b30b52ce36a'
CONTAINER_SHA256 = '001f34f2263bddebbf4a277d675918f1d68bef4c96537461d1fc495745ba8bb5'
MAIN_SHA256 = 'bee593b658d7658c1267ba95a0770f0236621150d830f822910e4bd65cd5e86d'
BOOTSTRAP_SHA256 = '9b44bb7c52755e430d87fb91201104eab1458fb3243de522ea31f55d780eb290'
VERSION_RE = re.compile(rb'AVSX3913 V[0-9]+\.[0-9]+-[EJ][0-9]{2}(?![0-9])')
# This is an internal build tag, not the public Main CPU release number.
# The mapping is established only for the exact European stock identity below.
RELEASE_TAGS = {b'AVSX3913 V5.43-E00': '1.50'}
COMPONENTS = {'Main CPU': '1.50', 'Sub CPU': '1.00', 'Front CPU': '1.00',
              'FPGA Program': '1.08', 'FPGA Data': '1.00', 'DV DSP': '1.10'}
BUILD_DISABLED = 'IC-9700 building is not yet supported; inverse encoder unproven'


def _invalid(detail):
    raise RecipeError(f'invalid IC-9700 container: {detail}', 'E_CODEC')


def _header(stock):
    # The 9700 has a build-tool string where the 7300 has its size table.
    # This is only a structural filter; the decoded model tag is authoritative.
    return (BOOTSTRAP_LENGTH + 0x78 <= len(stock) <= MAX_LENGTH and
            re.fullmatch(rb'[0-9]\.[0-9]{3}\.[0-9]{2}', stock[0x14:0x1c]) is not None and
            struct.unpack_from('<I', stock, 0x1c)[0] == 0x800000 and
            len(stock) >= 0x800038)


def recover_autokey(stock):
    """Recover key/start/feedback from erased-flash ramps and a vector anchor.

    Work is limited to the first 4 KiB and at most 32 distinct ramp starts.
    Backwards decoding uses p[pos-1] = (stored[pos] XOR p[pos])-pos+key.
    No release constants participate in the recovery.
    """
    anchors = []
    run = 1
    for pos in range(1, min(len(stock), 4096)):
        run = run + 1 if stock[pos] == (stock[pos-1] - 1) & 255 else 1
        if run == 16:
            anchors.append(pos - 15)
            if len(anchors) > 32:
                _invalid('too many padding anchors')
    candidates = {}
    for anchor in anchors:
        key = (stock[anchor] + anchor) & 255
        plain = bytearray(anchor + 1)
        plain[anchor] = 255
        for pos in range(anchor, 0, -1):
            plain[pos-1] = ((stock[pos] ^ plain[pos]) - pos + key) & 255
        for start in range(0x20, min(0x100, anchor - 7)):
            if plain[start:start+8] == ARM_VECTORS:
                candidates.setdefault((key, start, plain[start-1]), anchor)
    if len(candidates) != 1:
        _invalid('no unique autokey/vector anchor')
    (key, start, iv), anchor = next(iter(candidates.items()))
    return key, start, iv, anchor


def autokey_decode(stock, start, key, iv):
    if (type(start) is not int or not 0 <= start <= len(stock) <= MAX_LENGTH or
            type(key) is not int or not 0 <= key <= 255 or
            type(iv) is not int or not 0 <= iv <= 255):
        _invalid('autokey bounds')
    plain = bytearray(len(stock) - start)
    previous = iv
    for i, value in enumerate(memoryview(stock)[start:]):
        previous = value ^ ((previous + start + i - key) & 255)
        plain[i] = previous
    return plain


def lzss_decode(data, length, start=0, end=None):
    """Decode exactly length bytes, returning immutable output and input count.

    The zero-initialized ring is updated on each copied byte, including overlaps.
    Both the output allocation and input accesses are bounded before use.
    """
    end = len(data) if end is None else end
    if (type(length) is not int or not 0 < length <= MAX_LENGTH or
            type(start) is not int or type(end) is not int or
            not 0 <= start <= end <= len(data)):
        _invalid('LZSS bounds or output length')
    ring = bytearray(4096)
    output = bytearray(length)
    cursor, pos, written, flags, bits = 0xfee, start, 0, 0, 0
    while written < length:
        if not bits:
            if pos >= end:
                _invalid('truncated LZSS flags')
            flags = data[pos]
            pos += 1
            bits = 8
        if flags & 1:
            if pos >= end:
                _invalid('truncated LZSS literal')
            value = data[pos]
            pos += 1
            output[written] = ring[cursor] = value
            written += 1
            cursor = (cursor + 1) & 4095
        else:
            if pos + 2 > end:
                _invalid('truncated LZSS reference')
            lo, hi = data[pos], data[pos+1]
            pos += 2
            index = lo | ((hi & 0xf0) << 4)
            for j in range(min((hi & 15) + 3, length - written)):
                value = ring[(index + j) & 4095]
                output[written] = ring[cursor] = value
                written += 1
                cursor = (cursor + 1) & 4095
        bits -= 1
        flags >>= 1
    return bytes(output), pos - start


def locate_main(body):
    """Probe a bounded set of length-prefixed streams following the bootstrap.

    A complete stream consumes the declared packed length, apart from its final
    word alignment. This distinguishes a packed-size word from an output length.
    Only vector-bearing candidates incur a full decompression; total trial output
    is capped even for hostile headers.
    """
    candidates = []
    work = 0
    for offset in range(BOOTSTRAP_LENGTH + 8, BOOTSTRAP_LENGTH + 0x40, 4):
        if offset > len(body):
            break
        packed, length = struct.unpack_from('<II', body, offset-8)
        if not (8 <= packed <= len(body)-offset and 8 <= length <= MAX_LENGTH):
            continue
        prefix, _ = lzss_decode(body, 8, offset, offset+packed)
        if prefix != ARM_VECTORS:
            continue
        work += length
        if work > MAX_LENGTH:
            _invalid('main-image search exceeds output bound')
        main, consumed = lzss_decode(body, length, offset, offset+packed)
        if (consumed + 3) & ~3 == packed:
            candidates.append((main, offset, consumed, packed))
    if len(candidates) != 1:
        _invalid('no unique complete main-image stream')
    return candidates[0]


def version_tag(main):
    # Reject a second match without allocating a list proportional to input size.
    matches = VERSION_RE.finditer(main)
    first = next(matches, None)
    if first is None or next(matches, None) is not None:
        _invalid('no unique AVSX3913 model/version tag')
    return first.group()


class IC9700:
    name = 'ic9700-rza1-v1'
    model = 'IC-9700'

    def _unpack(self, stock):
        if not _header(stock):
            _invalid('missing model header or invalid container size')
        key, start, iv, anchor = recover_autokey(stock)
        body = autokey_decode(stock, start, key, iv)
        if body[:8] != ARM_VECTORS:
            _invalid('bootstrap vectors')
        main, offset, consumed, packed = locate_main(body)
        tag = version_tag(main)
        return body, main, tag, dict(key=key, start=start, iv=iv, padding_ramp=anchor,
                                    stream_offset=offset, bytes_consumed=consumed,
                                    packed_length=packed)

    def probe(self, stock):
        try:
            self._unpack(stock)
            return True
        except RecipeError:
            return False

    def decode(self, stock):
        body, main, tag, layout = self._unpack(stock)
        if (layout['key'], layout['start'], layout['iv'], layout['padding_ramp'],
                layout['stream_offset'], layout['bytes_consumed'], len(main)) != (
                0x2b, 0x38, 0x9c, 369, 0x10008, 2180593, 4215604):
            _invalid('layout differs from the proved E1.50 image')
        digests = dict(container_md5=hashlib.md5(stock).hexdigest(),
                       container_sha256=hashlib.sha256(stock).hexdigest(),
                       main_sha256=hashlib.sha256(main).hexdigest(),
                       bootstrap_sha256=hashlib.sha256(body[:BOOTSTRAP_LENGTH]).hexdigest())
        expected = dict(container_md5=CONTAINER_MD5, container_sha256=CONTAINER_SHA256,
                        main_sha256=MAIN_SHA256, bootstrap_sha256=BOOTSTRAP_SHA256)
        for name, digest in digests.items():
            if digest != expected[name]:
                raise RecipeError(f'{name}: stock digest does not match E1.50', 'E_MD5_MISMATCH')
        # This is a read-only authentication envelope over the whole stock file,
        # NOT a claim about an embedded main/component seal. external-md5 has no
        # on-file digest: digest_offset=0 is unused; the digest is in metadata.
        # Unknown component boundaries stay metadata, never fabricated domains.
        domain = SealDomain('main', 0, len(stock), 0, algorithm='external-md5')
        return Image({}, [domain], {
            'model': self.model, 'main': main, 'version_tag': tag.decode('ascii'),
            'main_length': len(main), 'load_address': LOAD_ADDRESS, 'entry': ENTRY,
            'bootstrap_length': BOOTSTRAP_LENGTH, 'container_length': len(stock),
            'preserved_components': {name: {'version': version, 'opaque': True}
                                     for name, version in COMPONENTS.items() if name != 'Main CPU'},
            'embedded_seals': 'unproven; complete stock authenticated by external MD5 and SHA-256',
            **layout, **digests})

    def release(self, stock, image):
        from ...tables import find_profile
        tag = version_tag(image.metadata.get('main', b''))
        version = RELEASE_TAGS.get(tag)
        if image.metadata.get('model') != self.model or version is None:
            _invalid('unproved IC-9700 model/build tag')
        profile = find_profile(hashlib.md5(stock).hexdigest())
        if profile is None:
            raise RecipeError('no exact IC-9700 stock release table', 'E_UNKNOWN_FIRMWARE')
        if profile.identity.model != self.model:
            raise RecipeError('stock table is for another radio', 'E_WRONG_RADIO')
        if profile.identity.version != version or profile.codec != self.name:
            raise RecipeError('stock table disagrees with the decoded build tag', 'E_WRONG_RELEASE')
        return version

    def validate_table(self, profile, image=None):
        from .validation import validate_table
        validate_table(profile, image)

    def capabilities(self, stock):
        from ...tables import capabilities
        return capabilities(stock)

    def generate(self, feature, stock, image, profile, identity, params, stock_path=None):
        raise RecipeError(profile.unavailable.get(feature, 'no proven IC-9700 feature table') +
                          '; ' + BUILD_DISABLED, 'E_NO_TABLE')

    def encode(self, stock, image):
        raise RecipeError(BUILD_DISABLED, 'E_CODEC')

    def verify(self, stock, output, image):
        raise RecipeError(BUILD_DISABLED, 'E_CODEC')

    def budget(self, stock, output, image):
        raise RecipeError(BUILD_DISABLED, 'E_CODEC')

    def summary(self, output, image):
        names = ('main_sha256', 'main_length', 'bootstrap_sha256', 'bootstrap_length',
                 'stream_offset', 'bytes_consumed', 'load_address', 'entry')
        return {name: image.metadata[name] for name in names}

"""705-specific conformance actions; stock lookup/SKIP is owned by the runner."""
import copy
import hashlib
from pathlib import Path
import struct

from ...engine import Build, md5, load_recipe, recipe_bytes
from ...errors import RecipeError
from ...radios import get_codec
from ...tables import load_profile
from .codec import (IC705, HEADER, MAIN_SIZE, STREAM, STREAM_HEADER, SLOT,
                    unpack, feedback_decode, feedback_encode, feedback_reverse,
                    checked_lzss, lzss_decode)


def execute(action, inp, stock_path):
    if action == 'ic705-feedback':
        plain = bytes(range(256))*33 + b'\xff'
        cipher, last = feedback_encode(plain, 100, 155)
        decoded, end = feedback_decode(cipher, 100, 155)
        reverse, initial = feedback_reverse(cipher, 100, last_clear=last)
        assert plain == decoded == reverse and initial == 155 and last == end
        # Restart the counter at each domain, retaining feedback only within aux1+2.
        left, previous = feedback_encode(plain[:939], 100, 31)
        right, _ = feedback_encode(plain[939:], 1039, previous)
        whole, _ = feedback_encode(plain, 100, 31)
        assert whole == left+right
        return {'inverse': True, 'length': len(cipher), 'md5': md5(cipher)}
    stock = stock_path.read_bytes()
    if action == 'ic705-wrong-table':
        table = load_profile(Path(__file__).resolve().parents[2]/inp['table'])
        # Exercise the other codec, bypassing only the earlier exact-MD5 refusal.
        table.identity.container_md5 = md5(stock)
        Build(stock, table)
        return {'accepted': True}
    b = Build(stock)
    codec = b.codec
    if action == 'ic705-inspect':
        from contextlib import redirect_stdout
        import io
        from ...cli import main
        text = io.StringIO()
        with redirect_stdout(text):
            status = main(['inspect', '--stock', str(stock_path)])
        assert status == 0 and f'IC-705 {b.identity.version},' in text.getvalue()
        return {'identity': b.identity.as_json(), 'exit': status}
    if action == 'ic705-unknown':
        from ...engine import identify
        changed = bytearray(stock)
        changed[12] ^= 1  # Header is outside seals; model/layout are still valid.
        identify(bytes(changed))
        return {'accepted': True}
    if action == 'ic705-no-ram-growth':
        space = b.image.spaces['body']
        assert not b.profile.regions and not space.grow and space.limit == space.base+len(space.data)
        space.data.append(0)
        codec.encode(stock, b.image)
        return {'accepted': True}
    clear, body, iv, domains, csize, consumed = unpack(stock)
    if action == 'ic705-ram-marker':
        from .codec import RAM_START, RAM_END
        marker = bytes((i*73+41) % 256 for i in range(RAM_END-RAM_START))
        recipe = {'fwmod': 1, 'id': 'ram-marker', 'title': 'RAM marker',
                  'summary': 'Synthetic emulator RAM proof', 'restricted': False,
                  'default': 'off', 'warnings': [], 'firmware': [b.identity.as_json()],
                  'ops': [{'op': 'write_into_padding', 'region': 'fwmod-ram',
                           'at': hex(RAM_START), 'bytes': marker.hex()}]}
        b.apply(load_recipe(recipe_bytes(recipe)))
        output, manifest = b.seal()
        decoded = codec.decode(output)
        assert decoded.spaces['body'].data[RAM_START-decoded.spaces['body'].base:] == marker
        return {'md5': md5(output), 'length': len(output), 'budget': manifest['budget'],
                'body_length': len(decoded.spaces['body'].data), 'marker_md5': md5(marker)}
    if action == 'ic705-inverses':
        assert feedback_encode(clear, HEADER, iv)[0] == stock[HEADER:HEADER+MAIN_SIZE]
        streams = {'main': (clear[STREAM:STREAM+csize], len(body), True)}
        sizes = struct.unpack_from('<8I', stock, 0x44)
        for domain in domains[1:]:
            cipher = stock[domain.start:domain.end]
            if not cipher:
                continue
            previous = ((cipher[0]^255)-0x4b)&255
            decoded, _ = feedback_decode(cipher, HEADER, previous)
            assert feedback_encode(decoded, HEADER, previous)[0] == cipher
            if domain.name == 'subcpu':
                a, an, z, zn = sizes[:4]
                streams['aux1'] = (decoded[:a], an, False)
                streams['aux2'] = (decoded[a:a+z], zn, False)
            else:
                length = sizes[5 if domain.name == 'dsp' else 7]
                streams[domain.name] = (decoded, length, False)
        checks = {}
        for name, (stream, length, tail) in streams.items():
            result = checked_lzss(stream, length, tail)
            independent, count = lzss_decode(stream, length)
            assert independent == result.data and count == result.consumed
            checks[name] = {'length': length, 'md5': md5(result.data), 'consumed': count}
        return {'feedback_inverse': True, 'lzss_same_as_section_7': True, 'streams': checks}
    if action == 'ic705-overflow':
        if inp['kind'] == 'ram':
            from .codec import RAM_END, BODY_BASE
            b.image.spaces['body'].data.extend(bytes(RAM_END-BODY_BASE-len(body)+1))
        else:
            # Incompressible synthetic main body still fits RAM, but exceeds LZSS slot.
            from ...conformance.run import lzss_data
            b.image.spaces['body'].data[:] = lzss_data({'kind': 'counter', 'length': len(body)})
        codec.encode(stock, b.image)
        return {'accepted': True}
    if action == 'ic705-malformed':
        changed = bytearray(stock)
        kind = inp['kind']
        if kind == 'truncated':
            codec.decode(stock[:-1])
        elif kind == 'header-size':
            struct.pack_into('<I', changed, 0x54, 0xffffffff)
            codec.decode(bytes(changed))
        else:
            planned = bytearray(clear)
            if kind == 'stream-size':
                struct.pack_into('<I', planned, STREAM_HEADER, SLOT+1)
            elif kind == 'output-size':
                struct.pack_into('<I', planned, STREAM_HEADER+4, 0xffffffff)
            elif kind == 'bootstrap':
                planned[0] ^= 1
            elif kind == 'embedded-subcpu':
                planned[0x262010] ^= 1
            elif kind == 'ej-lock':
                image = copy.deepcopy(b.image)
                image.spaces['body'].data[0x40] ^= 1
                codec.release(stock, image)
                return {'accepted': True}
            elif kind == 'build-tag':
                image = copy.deepcopy(b.image)
                image.spaces['body'].data[0x58] ^= 1
                codec.release(stock, image)
                return {'accepted': True}
            elif kind == 'header-tag':
                changed[4] ^= 1
                codec.release(bytes(changed), b.image)
                return {'accepted': True}
            else:
                raise ValueError(kind)
            cipher, _ = feedback_encode(planned, HEADER, iv)
            changed[HEADER:HEADER+MAIN_SIZE] = cipher
            changed[HEADER+MAIN_SIZE:HEADER+MAIN_SIZE+16] = hashlib.md5(cipher).digest()
            codec.decode(bytes(changed))
        return {'accepted': True}
    if action == 'ic705-tamper':
        output = codec.encode(stock, b.image)
        plan, _, iv, ds, _, _ = unpack(output)
        changed = bytearray(output)
        if inp['kind'] == 'header':
            changed[12] ^= 1  # Does not alter sizes or sealed payloads.
        else:
            plan = bytearray(plan)
            plan[0x26b000] ^= 1  # Valid transforms and seals, but protected graphics differ.
            cipher, _ = feedback_encode(plan, HEADER, iv)
            changed[HEADER:HEADER+MAIN_SIZE] = cipher
            changed[HEADER+MAIN_SIZE:HEADER+MAIN_SIZE+16] = hashlib.md5(cipher).digest()
        codec.verify(stock, bytes(changed), b.image)
        return {'accepted': True}
    if action == 'ic705-domains':
        output, manifest = b.seal()
        planned = codec.decode(output)
        for domain in planned.domains:
            digest = (bytes(16) if domain.start == domain.end else
                      hashlib.md5(output[domain.start:domain.end]).digest())
            assert digest == output[domain.digest_offset:domain.digest_offset+16]
        after = unpack(output)[0]
        protected = {}
        for check in b.profile.facts['protected_main']:
            start, length = check['offset'], check['length']
            assert after[start:start+length] == clear[start:start+length]
            protected[check['name']] = {'offset': start, 'length': length, 'md5': md5(after[start:start+length])}
        assert stock[domains[0].end+16:] == output[domains[0].end+16:]
        assert IC705().probe(stock) and get_codec(stock=stock).model == 'IC-705'
        return {'md5': md5(output), 'length': len(output), 'seals': manifest['output']['seals'], 'protected': protected}
    raise ValueError(action)

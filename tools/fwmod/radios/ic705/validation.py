"""Fail-closed validation of per-release 705 placement and identity evidence."""
import hashlib
import re
from ...errors import RecipeError
from ...tables import hexint
from .codec import BODY_BASE, HEADER, MAIN_SIZE, MAX_BODY


def need(ok, detail):
    if not ok:
        raise RecipeError(f'IC-705 table: {detail}', 'E_TABLE')


def digest(check):
    need(isinstance(check, dict) and {'length', 'md5'} <= set(check), 'incomplete evidence')
    need(type(check['length']) is int and check['length'] > 0, 'invalid length')
    need(isinstance(check['md5'], str) and re.fullmatch('[0-9a-f]{32}', check['md5']), 'invalid MD5')


def validate_table(profile, image=None):
    need(profile.identity.model == 'IC-705', 'model must be IC-705')
    need(profile.codec == 'ic705-feedback-lzss-v1', 'codec differs')
    need(re.fullmatch(r'\d\.\d\d-[EJ]', profile.identity.version), 'invalid release identity')
    need(not profile.features, 'no feature strategy is proved for this release')
    facts = profile.facts
    for field in ('body', 'header', 'ej_lock', 'build_tag', 'stock_repack'):
        need(isinstance(facts.get(field), dict), f'missing {field} evidence')
    body, header, lock, tag = (facts[n] for n in ('body', 'header', 'ej_lock', 'build_tag'))
    digest(body)
    digest(header)
    digest(tag)
    digest(facts['stock_repack'])
    need(hexint(body.get('addr')) == BODY_BASE and body['length'] <= MAX_BODY, 'body extent differs')
    need(header['length'] == HEADER and header.get('offset') == 0, 'header extent differs')
    fields = header.get('fields')
    need(isinstance(fields, list) and len(fields) == 7, 'all seven header fields are required')
    names, spans = set(), set()
    for field in fields:
        digest(field)
        need(isinstance(field.get('name'), str) and field['name'] not in names, 'invalid header field name')
        names.add(field['name'])
        pos = field.get('offset')
        need(type(pos) is int and 4 <= pos < pos+field['length'] <= HEADER, 'header field bounds differ')
        span = set(range(pos, pos+field['length']))
        need(not span & spans, 'overlapping header fields')
        spans |= span
    need(tag.get('header_field') in names, 'build tag must name a header field')
    checks = lock.get('checks')
    need(isinstance(checks, list) and len(checks) == 2, 'both E/J codes must be recorded')
    literals = facts.get('release_literals')
    need(isinstance(literals, list) and len(literals) >= 2, 'release literal evidence missing')
    positions = []
    for check in [tag, *checks, *literals]:
        digest(check)
        pos = hexint(check.get('addr'))-BODY_BASE
        need(0 <= pos < pos+check['length'] <= body['length'], 'evidence outside body')
        if check in literals:
            positions.append(pos)
    need(len(set(positions)) == len(positions), 'duplicate release literal evidence')
    need(checks[0]['length'] == checks[1]['length'] == 16, 'E/J codes must be 16 bytes')
    need(checks[0]['md5'] != checks[1]['md5'], 'E/J codes must be distinct')
    pointer = lock.get('pointer')
    need(isinstance(pointer, dict) and pointer.get('length') == 4, 'image-code pointer missing')
    pos = hexint(pointer.get('addr'))-BODY_BASE
    need(0 <= pos <= body['length']-4, 'pointer outside body')
    need(pointer.get('target') == checks[0]['addr'], 'pointer must target image region code')
    protected = facts.get('protected_main')
    need(isinstance(protected, list) and len(protected) == 5, 'protected main ranges missing')
    for check in protected:
        digest(check)
        pos = check.get('offset')
        need(type(pos) is int and 0 <= pos < pos+check['length'] <= MAIN_SIZE, 'protected range outside main')
    need(set(profile.regions) <= {'fwmod-ram'}, 'only marker-proved RAM is permitted')
    if profile.regions:
        region = profile.regions['fwmod-ram']
        proof = facts.get('free_ram')
        need(isinstance(proof, dict), 'RAM region needs its own marker proof')
        need((region.space, region.kind, region.start, region.end) ==
             ('body', 'free-ram', hexint(proof.get('start')), hexint(proof.get('end'))),
             'free RAM bounds differ from marker sweep')
        need(BODY_BASE+body['length'] <= region.start < region.end <= BODY_BASE+MAX_BODY,
             'RAM region overlaps stock or exceeds allocation')
        marker = proof.get('marker')
        digest(marker)
        need(marker['length'] == region.end-region.start and
             marker.get('observations_guest_ms') == [40000, 80000], 'incomplete marker observations')
    else:
        need('free_ram' not in facts and bool(profile.unavailable.get('free-ram')),
             'omitted RAM needs an explanation and no permission facts')
    if image is None:
        return
    need(header['md5'] == image.metadata['header_md5'], 'header evidence differs')
    data = image.spaces['body'].data
    for check in [body, tag, *checks, *literals]:
        pos = hexint(check['addr'])-BODY_BASE
        n = check['length']
        need(pos+n <= len(data) and hashlib.md5(data[pos:pos+n]).hexdigest() == check['md5'],
             'body/release evidence differs')
    need({d.name for d in image.domains} == {'main', 'subcpu', 'dsp', 'wlan'}, 'domain set differs')
    need(set(image.spaces) == {'body'}, 'unproved writable space')

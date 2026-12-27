"""Schema-1 validation for a radio with no proved writable spaces or strategies."""
import json
import re

from ...errors import RecipeError
from ...tables import ASSETS, FEATURES, placements


def need(condition, detail):
    if not condition:
        raise RecipeError(f'invalid IC-9700 release table: {detail}', 'E_TABLE')


def text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_table(profile, image=None):
    # The shared loader validates the JSON envelope, closed fields, hex addresses
    # and duplicate ids before constructing Profile. Check radio-owned constraints
    # here as well as types that survive that conversion (e.g. a list of regions).
    # Some empty values (e.g. {} instead of [] for regions) lose their type in
    # the shared Profile conversion. Retain the schema guarantee at the boundary.
    if profile.path.is_file():
        try:
            raw = json.loads(profile.path.read_text())
            need(isinstance(raw['regions'], list), 'regions must be an array')
        except (KeyError, TypeError, ValueError) as error:
            if isinstance(error, RecipeError):
                raise
            raise RecipeError(f'invalid IC-9700 table envelope: {error}', 'E_TABLE') from None
    need(profile.codec == 'ic9700-rza1-v1', 'codec')
    ident = profile.identity
    need(ident.model == 'IC-9700' and text(ident.version), 'model/version')
    need(isinstance(ident.container_md5, str) and
         re.fullmatch(r'[0-9a-f]{32}', ident.container_md5) is not None, 'stock MD5')
    need(isinstance(profile.facts, dict), 'facts must be an object')
    need(isinstance(profile.regions, dict) and not profile.regions,
         'no regions are proved writable')
    need(isinstance(profile.features, dict) and not profile.features,
         'no IC-9700 feature strategies are proved')
    need(isinstance(profile.unavailable, dict) and set(profile.unavailable) == set(FEATURES) and
         all(text(reason) for reason in profile.unavailable.values()),
         'every standard feature needs an omission reason')
    need(isinstance(profile.assets, dict) and set(profile.assets) == set(ASSETS),
         'all six asset classes are required')
    for name, asset in profile.assets.items():
        entries = placements(asset)
        need(bool(entries), f'{name}: empty placements')
        for record in entries:
            need(isinstance(record, dict), f'{name}: placement record')
            container = record.get('placement') == 'container'
            required = {'placement', 'location', 'evidence'} | ({'domain'} if container else set())
            need(record.get('placement') in ('container', 'factory') and
                 set(record) == required and all(text(v) for v in record.values()),
                 f'{name}: invalid placement fields (no writable space exists)')
            if container:
                need(record['domain'] == 'main', f'{name}: unknown domain')
    if image is not None:
        need(not image.spaces and len(image.domains) == 1 and
             image.domains[0].name == 'main' and not image.domains[0].editable,
             'read-only main domain required')
        from .codec import RELEASE_TAGS, version_tag
        metadata = image.metadata
        try:
            version = RELEASE_TAGS.get(version_tag(metadata['main']))
        except (KeyError, RecipeError):
            raise RecipeError('table image has no proved IC-9700 build tag', 'E_TABLE') from None
        need(ident.model == metadata.get('model') and
             ident.container_md5 == metadata.get('container_md5') and ident.version == version,
             'identity disagrees with decoded stock')
        profile.check_image(image)

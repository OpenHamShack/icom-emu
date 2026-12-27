"""One release-table schema for all codecs. No radio addresses or algorithms live here."""
from __future__ import annotations
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from .errors import RecipeError

PROFILES = Path(__file__).resolve().parent / 'radios'
FEATURES = ('region', 'gc-tx', 'logo', 'labels', 'loader', 'menu-tiles', 'fonts')
ASSETS = ('boot_logo', 'menu_tiles', 'fonts', 'label_text', 'coverage_tables', 'code')

def placements(asset):
    return asset if isinstance(asset, list) else [asset]

@dataclass
class Identity:
    model: str
    version: str
    container_md5: str
    def as_json(self):
        return dict(model=self.model, version=self.version, container_md5=self.container_md5)

@dataclass
class Region:
    id: str
    space: str
    kind: str
    start: int
    end: int
    evidence: str

@dataclass
class Profile:
    identity: Identity
    regions: dict[str, Region]
    facts: dict
    path: Path
    codec: str
    features: dict
    unavailable: dict
    assets: dict

    def check_image(self, image):
        domain_names = {d.name for d in image.domains}
        writable = {d.name for d in image.domains if d.editable}
        for name, asset in self.assets.items():
            for a in placements(asset):
                if a['placement'] != 'container':
                    continue
                if a['domain'] not in domain_names:
                    raise RecipeError(f'asset {name}: unknown sealed domain', 'E_TABLE')
                if 'space' in a and (a['space'] not in image.spaces or
                                     image.spaces[a['space']].domain != a['domain']):
                    raise RecipeError(f'asset {name}: space/domain mismatch', 'E_TABLE')
        for name, s in image.spaces.items():
            if s.domain not in writable or s.base > s.write_start or s.limit < s.base + len(s.data) or s.byteorder not in ('little','big'):
                raise RecipeError(f'space {name}: invalid writable domain or extent', 'E_TABLE')
        for feature, f in self.features.items():
            for r in f.get('regions', []):
                if r not in self.regions:
                    raise RecipeError(f'{feature}: unknown padding region {r}', 'E_TABLE')
            for check in f.get('checks', []):
                s = image.spaces.get(check['space'])
                start = hexint(check['addr']) - s.base if s else -1
                end = start + check['length']
                if s is None or start < 0 or end > len(s.data) or hashlib.md5(s.data[start:end]).hexdigest() != check['md5']:
                    raise RecipeError(f'{feature}: table evidence differs from stock', 'E_TABLE')

def hexint(value):
    if not isinstance(value, str) or re.fullmatch(r'0x[0-9a-f]+', value) is None:
        raise RecipeError('table addresses must be lowercase hex strings', 'E_TABLE')
    return int(value, 16)

def load_profile(path: Path) -> Profile:
    try:
        j = json.loads(path.read_text())
        allowed = {'fwmod_table', 'firmware', 'codec', 'facts', 'regions', 'assets', 'features', 'unavailable'}
        if not isinstance(j, dict) or set(j) != allowed or type(j['fwmod_table']) is not int or j['fwmod_table'] != 1:
            raise ValueError('expected release-table schema 1, with exactly the documented fields')
        ident = Identity(**j['firmware'])
        if not all(isinstance(x, str) and x for x in (ident.model, ident.version, j['codec'])) or re.fullmatch(r'[0-9a-f]{32}', ident.container_md5) is None:
            raise ValueError('invalid identity or codec')
        regions = {}
        for r in j['regions']:
            reg = Region(r['id'], r['space'], r['kind'], hexint(r['start']), hexint(r['end']), r['evidence'])
            if set(r) != {'id','space','kind','start','end','evidence'} or reg.id in regions or reg.kind not in ('padding','free-ram') or reg.end <= reg.start or not reg.evidence:
                raise ValueError('invalid or duplicate region')
            regions[reg.id] = reg
        if not isinstance(j['assets'],dict) or set(j['assets']) != set(ASSETS):
            raise ValueError('all six asset classes must declare placement')
        for name, asset in j['assets'].items():
            entries = placements(asset)
            if not entries:
                raise ValueError(f'asset {name}: empty placement list')
            for a in entries:
                if not isinstance(a, dict):
                    raise ValueError(f'asset {name}: invalid placement')
                required = {'placement','location','evidence'} | ({'domain'} if a.get('placement') == 'container' else set())
                optional = {'space'} if a.get('placement') == 'container' else set()
                if a.get('placement') not in ('container','factory') or not required <= set(a) or set(a)-required-optional or not all(isinstance(v,str) and v for v in a.values()):
                    raise ValueError(f'invalid asset placement: {name}')
        if not isinstance(j['facts'], dict) or not isinstance(j['features'], dict) or not isinstance(j['unavailable'], dict):
            raise ValueError('facts, features and unavailable must be objects')
        if set(j['features']) & set(j['unavailable']) or not set(FEATURES) <= set(j['features']) | set(j['unavailable']):
            raise ValueError('each standard feature needs either a table or an omission reason')
        for name, reason in j['unavailable'].items():
            if not isinstance(reason, str) or not reason:
                raise ValueError(f'{name}: omission needs a reason')
        for name, f in j['features'].items():
            if not isinstance(f, dict) or not isinstance(f.get('strategy'),str) or not f.get('evidence') or not isinstance(f.get('asset_classes'),list) or not f['asset_classes'] or any(a not in ASSETS for a in f['asset_classes']):
                raise ValueError(f'{name}: invalid strategy, evidence or asset dependencies')
            if name == 'gc-tx' and (f.get('restricted') is not True or f.get('default') != 'off'):
                raise ValueError('general-coverage TX must be restricted and default off')
            for check in f.get('checks', []):
                if set(check) != {'space','addr','length','md5'} or type(check['length']) is not int or check['length'] <= 0 or not isinstance(check['md5'],str) or re.fullmatch('[0-9a-f]{32}',check['md5']) is None:
                    raise ValueError('invalid evidence check')
                hexint(check['addr'])
        profile = Profile(ident, regions, j['facts'], path, j['codec'], j['features'], j['unavailable'], j['assets'])
        from .radios import get_codec
        get_codec(profile.codec).validate_table(profile)
        return profile
    except (KeyError, TypeError, ValueError) as e:
        if isinstance(e, RecipeError): raise
        raise RecipeError(f'{path}: invalid release table ({e})', 'E_TABLE') from None

def profiles(root=PROFILES):
    for path in sorted(root.glob('*/*.json')):
        yield load_profile(path)

def find_profile(container_md5, profiles=PROFILES):
    matches = [p for p in globals()['profiles'](profiles) if p.identity.container_md5 == container_md5]
    if len(matches) > 1:
        raise RecipeError('duplicate stock identity in release tables', 'E_TABLE')
    return matches[0] if matches else None

def table_for(identity):
    prof = find_profile(identity['container_md5'])
    if prof is None:
        raise RecipeError('no release table for this stock MD5', 'E_NO_TABLE')
    if prof.identity.model != identity['model']:
        raise RecipeError('release table is for another radio', 'E_WRONG_RADIO')
    if prof.identity.version != identity['version']:
        raise RecipeError('release table is for another release', 'E_WRONG_RELEASE')
    return prof

def feature_status(prof, feature):
    f = prof.features.get(feature)
    # Asset placement takes precedence, including when a feature table is omitted.
    dependencies = f['asset_classes'] if f else {
        'logo':['boot_logo'], 'menu-tiles':['menu_tiles'], 'fonts':['fonts'],
        'labels':['label_text'], 'region':['coverage_tables','code'],
        'gc-tx':['coverage_tables','code'], 'loader':['menu_tiles','code']}.get(feature, [])
    for name in dependencies:
        for a in placements(prof.assets[name]):
            if a['placement'] == 'factory':
                return {'status':'unavailable', 'code':'E_ASSET_NOT_IN_CONTAINER',
                        'reason':f"{name} lives on {a['location']}; updates never write it"}
    if f is None:
        return {'status':'unavailable', 'code':'E_NO_TABLE',
                'reason':prof.unavailable.get(feature,'no proven table for this feature')}
    return {'status':'available'}

def require_feature(identity, feature):
    prof = table_for(identity)
    status = feature_status(prof, feature)
    if status['status'] != 'available':
        raise RecipeError(status['reason'], status['code'])
    return prof.features[feature]

def capabilities(stock):
    from .engine import Build
    prof = Build(stock).profile
    return {name:feature_status(prof,name) for name in FEATURES}

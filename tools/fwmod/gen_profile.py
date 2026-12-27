"""Compatibility entry point: discover regions, preserve proven feature tables."""
import json
from .radios.ic7300.profile import profile as discover
from .tables import find_profile, ASSETS, FEATURES
from .engine import md5

def profile(container, *args, **kwargs):
    found = discover(container, *args, **kwargs)
    known = find_profile(md5(container))
    if known:
        result = json.loads(known.path.read_text())
        result['regions'] = found['regions']
        result['facts'].update(found['facts'])
        return result
    return {'fwmod_table':1, 'firmware':found['firmware'], 'codec':'ic7300-lzss-v1',
            'facts':found['facts'], 'regions':found['regions'],
            'assets':{a:{'placement':'container','domain':'main','space':'body',
                         'location':'unclassified main CPU update domain',
                         'evidence':'container decoded; feature proof still required'} for a in ASSETS},
            'features':{}, 'unavailable':{f:'Feature discovery and emulator proof required.' for f in FEATURES}}

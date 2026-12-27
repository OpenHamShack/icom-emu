"""Validation of the IC-7300 table strategies; no firmware bytes are stored here."""
from ...errors import RecipeError
from ...tables import hexint

COMMON={'strategy','asset_classes','evidence','checks','regions'}
COVERAGE={'body_base','scan_head','scan_tail','remap','remap_offset','mov_stock','mov_general',
          'common_diodes','regions_by_name','region_warning','general_warning','bands'}
LABELS={'body_base','encoding','printable','icon_below','alignment','relocation_region','tables'}
LOGO={'body_base','container_bias','space','region','pixel_format','stride_alignment',
      'placement_alignment','pointer_base','pointer_bias','screen','subtitle_top','centre',
      'ring_offset','headers','positions'}
LOADER={'body_base','registry_sd_card','menu_draw_call','menu_tile_entry','recipe_builder','license'}
MENU={'draw_call','command_entry','command'}

def need(ok,detail):
    if not ok:raise RecipeError(f'invalid feature table: {detail}','E_TABLE')
def number(v,lo=0,hi=0xffffffff):return type(v) is int and lo<=v<=hi
def align(v):return number(v,1) and v&(v-1)==0

def validate_table(profile, image=None):
    for name,f in profile.features.items():
        strategy=f['strategy']
        expected={'arm-diode-v1':COVERAGE,'pointer-text-v1':LABELS,'a8-arm-splash-v1':LOGO,
                  'sdk-loader-v1':LOADER,'loader-menu-v1':MENU}.get(strategy)
        need(expected is not None,f'{name}: unsupported strategy {strategy}')
        extra=set(f)-COMMON-expected-({'restricted','default'} if name=='gc-tx' else set())
        need(not extra,f'{name}: unknown fields {sorted(extra)}')
        need(expected<=set(f),f'{name}: missing required fields')
        if 'body_base' in f:hexint(f['body_base'])
        if strategy=='arm-diode-v1':
            for key in ('scan_head','scan_tail','remap'):
                need(isinstance(f[key],list) and f[key],key)
                for pair in f[key]:
                    need(isinstance(pair,list) and len(pair)==2,key)
                    value,mask=map(hexint,pair)
                    need(value<=0xffffffff and mask<=0xffffffff and value&mask==value,key)
            for key in ('mov_stock','mov_general','common_diodes'):need(hexint(f[key])<=0xffffffff,key)
            need(number(f['remap_offset']) and f['remap_offset']%4==0,'remap_offset')
            need(isinstance(f['regions_by_name'],dict) and f['regions_by_name'],'regions_by_name')
            for region in f['regions_by_name'].values():
                need(set(region)=={'number','extra_diodes','code','plan'},'region fields')
                need(number(region['code'],0,15) and isinstance(region['extra_diodes'],list),'region code/diodes')
                need(all(number(d,401,424) for d in region['extra_diodes']),'extra_diodes')
            bands=f['bands'];need(set(bands)=={'rx_hz','general_tx_hz','general_selector'},'bands')
            need(all(isinstance(pair,list) and len(pair)==2 and all(number(hz,1) for hz in pair) and pair[0]<pair[1] for pair in [bands['rx_hz']]+bands['general_tx_hz']),'band endpoints Hz')
        elif strategy=='pointer-text-v1':
            need(f['encoding']=='ascii' and f['printable']==[32,126],'encoding')
            need(number(f['icon_below'],0,256) and align(f['alignment']),'icon/alignment')
            need(isinstance(f['tables'],list) and f['tables'],'label tables')
            for d in f['tables']:
                required={'name','record','count','field','index_base','icon','max_length'}
                need(set(d)==required|({'base'} if 'base' in d else {'locator'}),'label descriptor keys')
                need(all(number(d[k],1) for k in ('record','count','max_length')),'record/count/max_length')
                need(number(d['field']) and d['field']+4<=d['record'] and d['field']%4==0 and number(d['index_base']) and type(d['icon']) is bool,'label pointer field')
                if 'base' in d:need(hexint(d['base'])%4==0,'label base alignment')
                else:
                    a=d['locator'];need(set(a)=={'anchor','index','next'} and number(a['index'],0,d['count']-2) and isinstance(a['anchor'],str) and isinstance(a['next'],str),'label locator')
        elif strategy=='a8-arm-splash-v1':
            need(f['pixel_format']=='a8' and align(f['stride_alignment']) and align(f['placement_alignment']),'logo format/alignment')
            for key in ('container_bias','pointer_base'):hexint(f[key])
            need(number(f['pointer_bias']) and isinstance(f['screen'],list) and len(f['screen'])==2 and all(number(v,1) for v in f['screen']),'logo bounds')
            for key in ('centre','ring_offset'):need(isinstance(f[key],list) and len(f[key])==2 and all(type(v) is int for v in f[key]),key)
            need(number(f['subtitle_top'],1,f['screen'][1]) and len(f['headers'])==2,'logo headers')
            for hdr in f['headers']:
                need(set(hdr)=={'addr','width','height','pointer'} and number(hdr['width'],1) and number(hdr['height'],1),'image header')
                need(hexint(hdr['addr'])%4==0,'image header alignment');hexint(hdr['pointer'])
            need(set(f['positions'])=={'ring_x','ring_y','word_x','word_y'},'logo positions')
            for addr in f['positions'].values():need(hexint(addr)%4==0,'instruction alignment')
        elif strategy=='sdk-loader-v1':
            for key in ('registry_sd_card','menu_draw_call','menu_tile_entry'):need(hexint(f[key])%4==0,key)
            need(f['recipe_builder']=='sdk/loader/build.py' and f['license']=='MIT (LICENSE)','loader provenance')
        elif strategy=='loader-menu-v1':
            hexint(f['draw_call']);hexint(f['command_entry']);need(number(f['command'],0,255),'menu command')
        if image is not None:
            body=bytes(image.spaces['body'].data)
            if strategy=='arm-diode-v1':
                from ...gen_region import _scan, _find
                import struct
                _scan(body,f,0)
                words=struct.unpack_from(f'<{len(body)//4}I',body);offset=f['remap_offset']//4
                hits=[i for i in _find(words,f['remap']) if i+offset<len(words) and words[i+offset]==int(f['mov_stock'],16)]
                need(len(hits)==1,'remap must match once')
            elif strategy=='pointer-text-v1':
                from ...gen_labels import resolve_tables,fields
                resolve_tables(body,f)
                entries=fields(body,f)
                for d in f['tables']:
                    texts=[len(e[5]) for e in entries if e[0].split('-')[0]==d['name'].split('-')[0]]
                    need(texts and max(texts)==d['max_length'],'maximum label length must agree with stock')

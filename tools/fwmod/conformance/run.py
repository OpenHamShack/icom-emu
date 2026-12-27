#!/usr/bin/env python3
"""Run cases.json. Missing stock inputs are SKIP, never PASS. See README.md."""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]))
from fwmod import engine, gen_region, gen_labels, gen_logo, gen_loader, vectors
from fwmod.tables import profiles, feature_status
from fwmod.errors import RecipeError
from fwmod.conformance import fixture
from icom_fw.lzss import compress, decompress


def subset(got, expected, where='result'):
    if isinstance(expected,dict):
        assert isinstance(got,dict), (where,got)
        for k,v in expected.items():
            assert k in got,(where,k)
            subset(got[k],v,f'{where}.{k}')
    else:
        assert got==expected,(where,got,expected)


def locate(identity, directory, cache=None):
    # Identity is authoritative; filenames are only candidates and may differ in a port.
    # One cache belongs to one run. Stat keys also invalidate changed/replaced inputs.
    if cache is None:
        cache = {}
    for p in sorted(directory.rglob('*.dat')):
        stat = p.stat()
        key = (p.resolve(), stat.st_size, stat.st_mtime_ns)
        if key not in cache:
            cache[key] = hashlib.md5(p.read_bytes()).hexdigest()
        if cache[key]==identity['container_md5']:
            return p
    return None


def lzss_data(desc):
    kind=desc['kind']
    if kind=='hex':return bytes.fromhex(desc['hex'])
    if kind=='zeros':return bytes(desc['length'])
    if kind=='counter':
        x=0x12345678;result=bytearray()
        for _ in range(desc['length']):
            x^=(x<<13)&0xffffffff;x^=x>>17;x^=(x<<5)&0xffffffff
            result.append(x&255)
        return bytes(result)
    if kind=='max-distance':
        # A unique prefix repeated after exactly 4095 bytes, with a competing
        # prefix just outside the window. Must exercise the window boundary.
        data=lzss_data({'kind':'counter','length':4095})
        return data+data[:18]
    if kind=='golden':return vectors.lzss_input()
    raise ValueError(kind)


def make_recipe(desc, identity, stock, build, stock_path):
    if 'ops' in desc:
        return {'fwmod':1,'id':desc.get('id','case'),'title':'Conformance','summary':'Synthetic conformance operations',
                'restricted':False,'default':'off','warnings':[],
                'firmware':[desc.get('identity',identity)],'ops':desc['ops'],**desc.get('metadata',{})}
    name=desc['generator'];params=dict(desc.get('params',{}))
    if name=='logo':
        width,height,rgba=vectors.synthetic_rgba()
        params.update(width=width,height=height,rgba=rgba,name='synthetic')
    return build.codec.generate(name,stock,build.image,build.profile,identity,params,stock_path)


def execute(case, stock_path=None):
    action=case['action'];inp=case.get('input',{})
    if action.startswith('ic705-'):
        from fwmod.radios.ic705.conformance import execute as execute_705
        return execute_705(action, inp, stock_path)
    if action=='lzss':
        data=lzss_data(inp);encoded=compress(data);decoded=decompress(encoded,len(data))
        assert decoded.data==data and decoded.consumed==len(encoded)
        return {'length':len(encoded),'md5':engine.md5(encoded)}
    if action=='decode-lzss':
        decoded=decompress(bytes.fromhex(inp['encoded']),inp['length'])
        return {'length':len(decoded.data),'md5':engine.md5(decoded.data),'consumed':decoded.consumed}
    if action=='output-path':
        from fwmod.cli import _guard_output, REPO
        _guard_output(REPO/'tasks'/'forbidden-output.dat')
        return {'accepted':True}
    if action=='truncate-codec':
        fixture.FixtureCodec().decode(fixture.stock()[:-1])
        return {'accepted':True}
    if action=='mask':
        gen_logo.mask_from_rgba(inp['width'], inp['height'], bytes.fromhex(inp['rgba']),
                                target_h=inp.get('target_h',44))
        return {'accepted':True}
    if action=='unknown-stock':
        data=bytearray(fixture.stock());data[0]^=1
        engine.Build(bytes(data))
        return {'accepted':True}
    if action=='validate':
        j=copy.deepcopy(inp['recipe']);engine.validate_recipe(j)
        return {'valid':True}
    if action=='validate-table':
        import tempfile
        from fwmod.tables import load_profile
        table=json.loads((HERE/inp['table']).read_text())
        for mutation in inp['mutations']:
            obj=table
            for key in mutation['path'][:-1]:obj=obj[key]
            if mutation.get('delete'):del obj[mutation['path'][-1]]
            else:obj[mutation['path'][-1]]=mutation['value']
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/'table.json';path.write_text(json.dumps(table))
            load_profile(path)
        return {'valid':True}
    if action=='table-capabilities':
        p=next(p for p in profiles() if p.identity.as_json()==inp['stock'])
        return {n:feature_status(p,n) for n in inp['features']}
    if action=='duplicate-stock-table':
        import tempfile
        from fwmod.tables import find_profile
        table=json.loads((HERE/inp['table']).read_text())
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            for name in ('a','b'):
                (root/name).mkdir()
                (root/name/'table.json').write_text(json.dumps(table))
            find_profile(table['firmware']['container_md5'],root)
        return {'accepted':True}
    if action=='probe':
        from fwmod.radios import get_codec
        return {'recognized':get_codec(inp['codec']).probe(stock_path.read_bytes())}
    if action=='identity':
        return engine.identify(stock_path.read_bytes()).as_json()
    synthetic=inp.get('fixture')=='synthetic-v1'
    stock=fixture.stock() if synthetic else stock_path.read_bytes()
    prof=fixture.profile(inp.get('factory_assets',False)) if synthetic else None
    def build():return engine.Build(stock,copy.deepcopy(prof),allow_restricted=inp.get('allow_restricted',False))
    b=build();identity=b.identity.as_json()
    if not synthetic:
        assert identity==inp['stock'],'stock identity disagrees with codec/header'
    if action=='cli':
        from fwmod.conformance.cli import execute as execute_cli
        return execute_cli(inp, stock, b)
    if action=='decode':
        return {'identity':identity, 'summary':b.codec.summary(stock,b.image),
                'writable_spaces':list(b.image.spaces),
                'preserved_components':b.image.metadata['preserved_components']}
    if action=='table-identity':
        profile=copy.deepcopy(b.profile)
        for name,value in inp['identity'].items():setattr(profile.identity,name,value)
        engine.Build(stock,profile)
        return {'accepted':True}
    if action=='codec-call':
        method=inp['method']
        if method=='generate':
            b.codec.generate(inp['feature'],stock,b.image,b.profile,identity,inp.get('params',{}),stock_path)
        elif method=='encode':b.codec.encode(stock,b.image)
        elif method=='verify':b.codec.verify(stock,stock,b.image)
        elif method=='budget':b.codec.budget(stock,stock,b.image)
        else:raise ValueError(f'unsupported codec-call method {method}')
        return {'accepted':True}
    if action=='capabilities':return engine.capabilities(stock)
    if action=='feature-evidence':
        prof=copy.deepcopy(b.profile)
        prof.features[inp['feature']]['checks'][0]['md5']='0'*32
        prof.check_image(b.image)
        return {'accepted':True}
    if action=='factory-capabilities':return {n:feature_status(prof,n) for n in inp['features']}
    if action=='corrupt-seal':
        bad=bytearray(stock);bad[inp['offset']]^=1
        # A deliberately supplied matching table reaches the codec seal check.
        prof=copy.deepcopy(prof or b.profile);prof.identity.container_md5=engine.md5(bad)
        engine.Build(bytes(bad),prof)
        return {'accepted':True}
    if action=='verify-tamper':
        output=bytearray(b.codec.encode(stock,b.image));output[0]^=1
        output[192:208]=hashlib.md5(output[:128]).digest()
        b.codec.verify(stock,bytes(output),b.image)
        return {'accepted':True}
    if action=='table-evidence':
        b.profile.features={'logo':{'asset_classes':['boot_logo'],'checks':[{'space':'cpu','addr':'0x1000','length':4,'md5':'0'*32}]}}
        b.profile.check_image(b.image)
        return {'accepted':True}
    if action=='profile-padding':
        b.image.spaces['cpu'].data[16]=1
        b._check_region(b.profile.regions['zero'])
        return {'accepted':True}
    if action=='feature':
        engine.require_feature(identity,inp['feature'])
        return {'available':True}
    recs=[engine.load_recipe(engine.recipe_bytes(make_recipe(r,identity,stock,b,stock_path))) for r in inp.get('recipes',[])]
    if action=='atomic':
        for r in recs[:-1]:b.apply(r)
        snap=copy.deepcopy((b.image,b.changes,b.recipes,b.groups))
        try:b.apply(recs[-1])
        except RecipeError as e:
            assert (b.image,b.changes,b.recipes,b.groups)==snap,'refusal changed build state'
            return {'refusal':e.code,'unchanged':True}
        raise AssertionError('atomic case did not refuse')
    if action=='order':
        other=build()
        for r in recs:b.apply(r)
        for r in reversed(recs):other.apply(r)
        out,man=b.seal();out2,man2=other.seal()
        assert out==out2 and man['budget']==man2['budget']
        # recipes retain requested order; changes are sorted, output and budget identical.
        return {'independent':True,'md5':engine.md5(out),'length':len(out)}
    for r in recs:b.apply(r)
    output,manifest=b.seal()
    # Revert must return the original file exactly, without recompression.
    if not synthetic:assert engine.stock_copy(stock)==stock
    result={'md5':engine.md5(output),'length':len(output),'length_equals_stock':len(output)==len(stock),
            'recipes':[r.id for r in b.recipes], 'changes':len(manifest['changes']),
            'budget':manifest['budget'],'manifest':manifest}
    preserved = {}
    for check in inp.get('preserve', []):
        start, length = check['offset'], check['length']
        assert 0 <= start < start+length <= len(stock)
        before, after = stock[start:start+length], output[start:start+length]
        assert before == after, ('protected range changed', check['name'])
        preserved[check['name']] = engine.md5(after)
    if preserved:
        result['preserved'] = preserved
    for check in inp.get('reads',[]):
        assert b.read(check['space'],int(check['addr'],16),len(bytes.fromhex(check['hex'])))==bytes.fromhex(check['hex'])
    return result


def run_case(case, directory, cache=None):
    inp=case.get('input',{}); stock_path=None
    if 'stock' in inp and case['action']!='table-capabilities':
        stock_path=locate(inp['stock'],directory,cache)
        if stock_path is None:return 'SKIP',f"missing stock {inp['stock']['model']} {inp['stock']['version']} MD5 {inp['stock']['container_md5']}"
    expected=case['expected']
    try:
        if inp.get('fixture')=='synthetic-v1':
            # Registration is scoped to this adapter; production never recognizes TEST.
            def fixture_table(digest):
                profile = fixture.profile(inp.get('factory_assets',False))
                return profile if digest == profile.identity.container_md5 else None
            with patch('fwmod.engine.get_codec',lambda *a,**k:fixture.FixtureCodec()), patch('fwmod.tables.table_for',lambda *a,**k:fixture.profile(inp.get('factory_assets',False))), patch('fwmod.engine.find_profile',fixture_table):
                got=execute(case,stock_path)
        else:got=execute(case,stock_path)
    except RecipeError as e:
        if expected.get('refusal')==e.code:return 'PASS',e.code
        raise AssertionError(f'expected {expected}, got refusal {e.code}: {e}') from e
    assert 'refusal' not in expected or case['action']=='atomic',('expected refusal',expected,got)
    subset(got,expected)
    return 'PASS',''


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--cases',type=Path,default=HERE/'cases.json')
    ap.add_argument('--stock-dir',type=Path,default=Path(os.environ.get('ICOM_FW_DIR',HERE.parents[2]/'private/ic7300')))
    ap.add_argument('--report',type=Path)
    ap.add_argument('--only',default='')
    a=ap.parse_args();manifest=json.loads(a.cases.read_text());assert manifest['fwmod_conformance']==1
    results=[]; stock_cache={}
    for c in manifest['cases']:
        if a.only not in c['id']:continue
        try:status,detail=run_case(c,a.stock_dir,stock_cache)
        except Exception as e:status,detail='FAIL',f'{type(e).__name__}: {e}'
        print(f"{status} {c['id']}"+(f': {detail}' if detail else ''),flush=True)
        results.append({'id':c['id'],'status':status,'detail':detail})
    counts={s:sum(r['status']==s for r in results) for s in ('PASS','SKIP','FAIL')}
    print(json.dumps(counts),flush=True)
    if a.report:a.report.write_text(json.dumps({'counts':counts,'cases':results},indent=2)+'\n')
    return bool(counts['FAIL'])

if __name__=='__main__':raise SystemExit(main())

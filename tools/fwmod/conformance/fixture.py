"""Entirely synthetic two-domain container; never represents a real radio.

The independent cpu/assets/display address spaces exercise the public codec
contract without depending on any firmware. No network, emulator or compiler.
"""
import hashlib
from pathlib import Path
from ..codec import Image, Space, SealDomain
from ..errors import RecipeError
from ..tables import Profile, Identity, Region, ASSETS

class FixtureCodec:
    name, model = 'conformance-synthetic-v1', 'TEST'
    def validate_table(self, profile, image=None): pass
    def probe(self, stock): return len(stock)==224
    def decode(self, stock):
        if len(stock)!=224:
            raise RecipeError('truncated synthetic container','E_CODEC')
        domains=[SealDomain('main',0,128,192,editable=True),SealDomain('display',128,192,208,editable=True)]
        for d in domains:
            if hashlib.md5(stock[d.start:d.end]).digest()!=stock[d.digest_offset:d.digest_offset+16]:
                raise RecipeError('synthetic seal mismatch','E_MD5_MISMATCH')
        return Image({'cpu':Space(bytearray(stock[:64]),0x1000,0x1000,0x1100,'main',True),
                      'assets':Space(bytearray(stock[64:128]),0,0,64,'main'),
                      'display':Space(bytearray(stock[128:192]),0x2000,0x2000,0x2040,'display')},domains)
    def release(self, stock, image): return '1.0'
    def encode(self, stock, image):
        if len(image.spaces['cpu'].data)>64:
            raise RecipeError('synthetic CPU slot overflow','E_BUDGET')
        data=b''.join(bytes(image.spaces[n].data) for n in ('cpu','assets','display'))
        return data+hashlib.md5(data[:128]).digest()+hashlib.md5(data[128:192]).digest()
    def verify(self, stock, output, image):
        check=self.decode(output)
        if any(s.data!=check.spaces[n].data for n,s in image.spaces.items()):
            raise RecipeError('synthetic round trip differs','E_INTERNAL')
    def budget(self, stock, output, image):
        return {'cpu_slot':{'used':len(image.spaces['cpu'].data),'capacity':64,'free':64-len(image.spaces['cpu'].data)}}
    def summary(self, output, image): return {'domains':{d.name:output[d.digest_offset:d.digest_offset+16].hex() for d in image.domains}}

def stock():
    data=bytes(192)
    return data+hashlib.md5(data[:128]).digest()+hashlib.md5(data[128:]).digest()

def profile(factory=False):
    assets={a:{'placement':'container','space':'cpu','domain':'main','location':'synthetic main','evidence':'synthetic fixture'} for a in ASSETS}
    assets['code'] = [assets['code'], {'placement':'container','space':'display',
                      'domain':'display','location':'synthetic display CPU',
                      'evidence':'synthetic second sealed domain'}]
    if factory:
        for a in ('boot_logo','menu_tiles','fonts'):
            assets[a]={'placement':'factory','location':'sub CPU factory serial flash IC6211','evidence':'synthetic placement example, not a real codec'}
    return Profile(Identity('TEST','1.0',hashlib.md5(stock()).hexdigest()),
        {'zero':Region('zero','cpu','padding',0x1010,0x1040,'synthetic zeros'),
         'grow':Region('grow','cpu','free-ram',0x1040,0x1100,'synthetic extension')},
        {},Path(__file__),'conformance-synthetic-v1',{},
        {n:'no proven table in synthetic fixture' for n in ('region','gc-tx','logo','labels','loader','menu-tiles','fonts')},assets)

"""Release selection shared by loader/app builds, emulator tests and fwmod.

Profiles contain addresses, release values, discovery anchors and stock hashes only. Firmware
bytes and generated headers/binaries stay in private or ignored build directories.
HB_FW selects a release for subprocess-based tests; --fw takes precedence.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEFAULT = '1.42'
RELEASES = ('1.40', '1.41', '1.42')


class Profile:
    def __init__(self, version: str | None = None):
        self.version = version or os.environ.get('HB_FW', DEFAULT)
        if self.version not in RELEASES:
            raise ValueError(f'unsupported loader release {self.version!r}; choose {", ".join(RELEASES)}')
        self.data = json.loads((HERE / 'profiles' / f'{self.version}.json').read_text())
        if self.data['version'] != self.version:
            raise ValueError('profile version mismatch')
        self.addresses = {k: int(v['value'], 16) for k, v in self.data['addresses'].items()}

    def addr(self, name: str) -> int:
        return self.addresses[name]

    def value(self, name: str) -> int:
        return int(self.data["values"][name]["value"], 16)

    @property
    def stock(self) -> Path:
        directory = Path(os.environ.get('ICOM_FW_DIR', REPO / 'private/ic7300'))
        name = f'7300_{self.version.replace(".", "")}.dat'
        for path in (directory / name, directory / 'versions' / name):
            if path.is_file():
                return path
        raise FileNotFoundError(f'{name} missing in {directory} or its versions/ directory')

    @property
    def output(self) -> Path:
        return REPO / 'scratch' / f'hb_loader_{self.version.replace(".", "")}.dat'

    def validate(self, stock: bytes, body: bytes) -> None:
        for key, content in [('container_md5', stock), ('body_md5', body)]:
            if hashlib.md5(content).hexdigest() != self.data[key]:
                raise ValueError(f'not stock IC-7300 {self.version}: {key} mismatch')
        base = self.addr('BODY_BASE')
        for row in self.data['checks']:
            off = self.addr(row['address']) - base
            if hashlib.md5(body[off:off + row['length']]).hexdigest() != row['md5']:
                raise ValueError(f'{self.version}: {row["address"]} stock check mismatch')

    def header(self) -> str:
        rows = ['/* Generated from sdk/loader/profiles; addresses only. */',
                '#ifndef HB_RELEASE_ADDRESSES_H', '#define HB_RELEASE_ADDRESSES_H',
                f'#define HB_FW_BUILD 0x{self.version.replace(".", "")}',
                f'#define HB_APP_CATALOG_FIRST {self.data["catalog_index"] + 1:#x}']
        rows += [f'#define HB_ADDR_{name} {addr:#x}' for name, addr in sorted(self.addresses.items())]
        rows += [f'#define HB_VALUE_{name} {self.value(name):#x}' for name in sorted(self.data['values'])]
        rows += ['#endif', '']
        return '\n'.join(rows)

    def cflags(self, work: Path) -> list[str]:
        header = work / 'fw_release.h'
        header.write_text(self.header())
        return ['-include', str(header)]

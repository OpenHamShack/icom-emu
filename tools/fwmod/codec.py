"""Radio-neutral codec contract; see FWMOD-SPEC.md, Adding a radio.

A domain is a sealed container range, not an address space. Multiple disjoint
spaces can map to one domain, and one container can have many domains.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Protocol

@dataclass
class Space:
    data: bytearray
    base: int
    write_start: int
    limit: int
    domain: str
    grow: bool = False
    byteorder: str = 'little'

@dataclass(frozen=True)
class SealDomain:
    name: str
    start: int
    end: int
    digest_offset: int
    algorithm: str = 'md5'
    editable: bool = False

@dataclass
class Image:
    spaces: dict[str, Space]
    domains: list[SealDomain]
    metadata: dict = field(default_factory=dict)

class Codec(Protocol):
    name: str
    model: str
    def validate_table(self, profile, image: Image | None = None) -> None: ...
    def generate(self, feature, stock, image, profile, identity, params, stock_path=None) -> dict: ...
    def probe(self, stock: bytes) -> bool: ...
    def decode(self, stock: bytes) -> Image: ...
    def release(self, stock: bytes, image: Image) -> str: ...
    def encode(self, stock: bytes, image: Image) -> bytes: ...
    def verify(self, stock: bytes, output: bytes, image: Image) -> None: ...
    def budget(self, stock: bytes, output: bytes, image: Image) -> dict: ...
    def summary(self, output: bytes, image: Image) -> dict: ...

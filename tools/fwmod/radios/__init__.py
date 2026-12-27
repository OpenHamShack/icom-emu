"""Codec registration lives here; adding a radio never changes the engine."""
from ..errors import RecipeError

def codecs():
    from .ic7300.codec import IC7300
    from .ic9700.codec import IC9700
    from .ic705.codec import IC705
    return (IC7300(), IC9700(), IC705())

def get_codec(name=None, stock=None):
    found = [c for c in codecs() if c.name == name] if name else [
        c for c in codecs() if c.probe(stock)]
    if len(found) != 1:
        raise RecipeError('no unique registered container codec', 'E_CODEC')
    return found[0]

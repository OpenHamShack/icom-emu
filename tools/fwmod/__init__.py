"""fwmod: data-driven modifications to a user-supplied firmware update file.

A *recipe* (JSON, docs/FWMOD-SPEC.md) is a list of byte-level operations against one firmware
identity, each carrying the bytes it expects to find, so a recipe applied to the wrong
firmware fails closed. `engine` applies recipes to a user-supplied stock container and seals
the result; `gen_*` are the small, pure functions that turn wizard choices (an image, a
region, label text, loader options) into recipes. This Python package is the reference
implementation the no_std Rust port is checked against, byte for byte.
"""

FORMAT_VERSION = 1

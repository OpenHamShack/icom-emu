# Vendored: SQ6EMM's IC-705 .dat decoder (MIT)

`ic705_decode.py` and `extract_streams.py` are copied unchanged from Dawid SQ6EMM's
[ic705-ic9700-ic905-bring-your-own-firmware](https://github.com/sq6emm/ic705-ic9700-ic905-bring-your-own-firmware),
commit `a91231f64e8afbe34353994786e8276a3b54f1a9` (13 Nov 2026), under its MIT licence
(`LICENSE` here).

Why vendored: `build_flash.py` used to import them from a checkout outside the repo
(`ICOM_BYOF_DIR`). That broke on the build host, and it would break for the native apps,
which turn an Icom update file into a flash image themselves. `ICOM_BYOF_DIR` still
overrides this copy, for trying newer upstream versions. Update by copying the two files
again and changing the commit above.

They decode the update file only. No Icom bytes are in the repo.

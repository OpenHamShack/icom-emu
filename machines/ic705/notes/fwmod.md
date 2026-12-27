# IC-705 fwmod evidence

Inputs now include all 24 E110–E140 and J108–J140 releases in the supplied private
`firmware/MANIFEST.json`. Each file is checked against that manifest's size and
SHA-256 before measuring its table. Only MD5s, lengths and addresses are recorded;
containers, decoded images, output images and screens stay private. E140's input
MD5 is `2c9c1d7f3fc80ef173e01d841cd1248a`, length 12,279,020.
No private patch JSON, patcher, closed runtime, wfview or external GPL implementation
was read or copied. The codec imports the already-vendored MIT decoder and preserves
its LICENSE. QEMU is the explicitly supplied, pinned v11.1.1 build tool.

The enabled build is stock repack plus the engine's explicit main-body operations.
There are no optional feature strategies. Each release has its own omission reasons
under `tools/fwmod/radios/ic705/`. Bootstrap/loader, embedded sub CPU, graphics,
fonts, FPGA and WLAN are protected; no raw graphics/font space is exposed.

## Release tables and repack command

`release()` selects the table by whole-file MD5, then derives the version from
the main image's repeated release literals and the region from the header build
field. Header fields, build-tag evidence, region-code locations and hashes, and
the comparison-code pointer all come from that table's `facts`. An unlisted file
is `E_UNKNOWN_FIRMWARE`; incompatible model/layout or conflicting release evidence
is `E_CODEC`. The image tag is a build identifier, not the public release version.
The generator independently disassembles both PC-relative pointer loads and both
ADR consumers for every release, rather than copying E140's function offset.

Generate facts with `PYTHONPATH=tools python3 -m fwmod.radios.ic705.discovery
--firmware private/ic705/firmware`. Every repack is re-decoded, its four seals
checked, its body compared with the input using both LZSS decoders, and protected
domains compared byte for byte. Each table pins its repack MD5 and length in
`facts.stock_repack`. The J updaters omit the sub CPU update; that code placement
is declared as factory flash rather than an editable container asset.
The protected constant region has the same MD5 in all 24 inputs, supporting the
existing font-record placements without transferring offsets from different bytes.

The public command is:

```
tools/fwmod/fwmod build --repack --stock private/ic705/705E140.dat -o scratch/705E140-repack.dat
```

It writes the image, manifest and diff. Repack output and sidecars must resolve
under this repository's ignored `private/` or `scratch/` roots. The command cannot
overwrite its input or mix repacking with recipes. It dispatches through any
registered codec; decode-only codecs still refuse encoding. `fwmod stock` retains
its existing meaning of a checked, byte-identical revert.

The conformance runner caches discovery hashes for one run, keyed by resolved path,
size and nanosecond mtime. Whole-file MD5 remains authoritative; filenames are not.

## Per-release emulator evidence

Static analysis produced the tables without emulator access. All 24 boot checks, the
per-release marker sweeps and the 705/7300/9700 boot regressions were then run by
the pre-review (25 Nov 2026), inside the build host
container:
- 24/24 stock/repack pairs boot, and each repack's screen matches its own stock;
- 24/24 repack MD5s equal the table pins;
- all three regressions pass.
Only E140 declares a free-RAM region. J140's candidate sweep also passed, but a
passing sweep does not grant space by itself, and J140's static layout has not been
reviewed. The other 22 candidates failed their own sweeps. The other 23 tables
declare no region and explain why. Their spaces cannot grow through either the
engine or a direct codec encode.

The build host command is in `fwmod.radios.ic705.matrix`'s module help. It boots
an E140 reference against the unchanged regression hash, boots each stock/repack
pair with `build_flash.py`'s per-release chip-version arguments, compares each pair's
screen hashes, and runs the full candidate marker sweep at 40/80 guest seconds
after MENU/SET/EXIT. A RAM sweep failure is recorded separately from repack boot
success. E140's already-declared RAM also gets the encoded-marker loading test.
Only stock, exact recipe-free repacks and synthetic RAM markers are emulator-run;
no TX commands or restricted recipes are used. A passing report does not grant RAM
permission automatically: inspect each release's own static layout and sweep before
adding a region. Earlier body lengths may overlap E140's candidate gap.

## Original E140 evidence

## Container and inverse

The main seal covers stored bytes at `[100,10223716)`, the sub-CPU seal the combined
aux streams at `[10223732,10243666)`, FPGA at `[10243682,11695976)`, and WLAN at
`[11695992,12279002)`. Each digest immediately follows its domain. Header, footer,
component lengths and every domain digest are checked before writable data appears.
Sub-CPU embedded copies are compared with the sealed tail group. Every transformed
stream is bounded and completely consumed (main permits up to three FF pad bytes).

The main load address is **0x20005000**, from the vendored decoder/bootstrap and
`build_flash.py`, not from the task brief. Stock output length is 0x364ddc;
MD5 `62fbe39f29bcf0b3cc341b861912047d`. Stock stored main stream is 2,071,976
bytes; both decoders consume 2,071,975. The inverse uses the existing §7 compressor,
FF alignment to four bytes and the original feedback IV. It retains bytes after
the new stream rather than treating apparent padding as a new writable asset.
All other sealed domains remain byte-identical, including their digests.

§7 LZSS and the MIT decoder agree on ring initialization, cursor, flags, absolute
indices, overlapping matches and output stopping. Conformance compares their
results and consumed lengths for main, aux1, aux2, FPGA and WLAN. It also tests the
feedback encode/decode/reverse inverse synthetically and re-encodes every original
feedback domain exactly. This establishes an inverse rather than assuming a
read-only decoder establishes an encoder.

The main build tag is at +0x50 and matches header field 0; it is not release 1.40.
Five independent NUL-delimited release literals say 1.40. `release()` derives the
version from their unique frequency and cross-checks the build tag. E/J identity:

| object | address | length | MD5 |
|---|---|---|---|
| image region code | 0x20005040 | 16 | c353d63fbe42184391a46ab8caaba8b3 |
| fixed comparison code | 0x2002f3d4 | 16 | fe0667816e6d982d51793d9da2011d6c |

The image code is unique; the fixed code is different. The ARM ADR at 0x2002f304
addresses the fixed code. The LDR at **0x2002f318 is an instruction**, reading
literal 0x2002f3e8, which contains 0x20005040. The three memcmp calls compare 16
bytes. The E140 table pins both code hashes and the literal pointer; it does not
claim a J release table or cross-region updater acceptance.

## Free RAM

The safe region is `[0x2036a000,0x2037f000)`, 86,016 bytes, with a 4 KiB guard below
the first initialized data. Static evidence from this same E140 image:

- The Thumb scatter loader at 0x200052c8 visits 16-byte records. Record 0x2000530c
  copies 0x1f44 bytes from 0x20367e98 to 0x20380000, through 0x200052ec.
- Record 0x2000531c zeroes 0x4aeefc bytes at 0x20381f44 through 0x200052fc,
  ending at 0x20830e40. Its nominal source, 0x20369ddc, is the stock image end;
  the zero handler does not read it.
- The reset code's stack-top literal at 0x200050d0 is 0x20830e40; exception
  stacks grow downward there. No aligned image word points into the chosen gap.

Dynamic evidence: the pinned QEMU machine was given a synthetic nonzero marker in
every byte before startup, using its generic loader. The entire region retained
MD5 `f15aa53781ec77f601d7c7f1d20a7c92` at 40,000 guest ms, then at 80,000 guest ms
after front-panel MENU/SET/EXIT activity. The main screen at 40 s matched the
existing stock regression. No TX command or restricted build was involved. This
is evidence for the tested startup/UI paths, not a general heap/stack proof for
arbitrary future features. The engine can extend only the declared free-ram region;
encoding also enforces its upper bound and the compressed-stream slot budget.

A second sweep used **only the codec-encoded main image**, without QEMU's generic
loader. The engine's full-region `write_into_padding` case produces 12,279,020
bytes, MD5 `e498e92f45b829bafc84314d1b770ddd`, main length 0x37a000. This image
also reaches the stock main screen and preserves every marker at 40/80 guest
seconds after UI activity. Thus both startup preservation and the extended
compressed-image loading path have been exercised. Stock, repack and encoded RAM
marker screens all have length 391,695 and MD5 `2bec0e993cda00c5c0ed2468d98bd85a`.

## Assets and omissions

The existing updater/flash-map evidence places graphics in main-domain
0x26b000–0x5effff and the two TrueType records at 0x600000 and 0x9a2588 (flash
0xc00000 and 0xfa2588). Main-body pointers/strings place UI descriptors, text and
coverage tables in the main image; sub-CPU code is also present in aux1+aux2.
These broad placements do **not** prove a particular logo/tile descriptor or pixel
format. No header/pointer for a replaceable splash is claimed.

Destination selection remains untraced: the factory region/language record is
missing from blank EEPROMs. Known 4 m table entries do not establish market names
or which record byte selects them. Accordingly `region` and `gc-tx` are unavailable.
No RX recipe is needed. Labels need a proved record layout, encoding and TrueType
pixel-width check; logo needs a unique header/consumer; fonts need a replacement
format and renderer check. No MIT 705 SDK loader/menu hooks exist. Future gc-tx
must be restricted, default off and byte-tested only, never emulator-run.

Portable cases live in the existing conformance manifest. The emulator harness is
`fwmod.radios.ic705.emulator`, also reached by `fwmod verify`. It accepts only the
exact stock repack, uses FIFO transports, compares the existing main-screen hash
without updating it, and leaves all images/logs outside the repository.

## Local single-release verification

`fwmod verify` uses the same version-aware screen comparison as the full matrix.
For a release other than E140, it first validates `private/ic705/705E140.dat`
against the existing regression hash, then uses that screen to recognize the
release's stock and repack screens. Their full hashes must still match each
other. Without the E140 anchor it refuses explicitly. Only exact, recipe-free
stock repacks are accepted; no TX build is introduced.

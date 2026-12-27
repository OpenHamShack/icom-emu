# Building the ready-made downloads

Each release attaches one "ready-made" archive per OS. They all contain a
prebuilt `qemu-system-arm` (the custom RZ/A1 machines) plus the emulator source,
so users need not compile QEMU. The Python side needs no GUI toolkit — the live
window is QEMU's own GTK display, built into the binary.

Asset names (the website's Downloads page matches these):

| OS | asset | build host | script |
| --- | --- | --- | --- |
| Linux x86_64 | `icom-emu-<version>-linux-x86_64.tar.gz` | glibc Linux + `libgtk-3-dev` | `packaging/build-linux.sh` |
| macOS | `icom-emu-<version>-macos.dmg` | a Mac (Apple-silicon or Intel) + Homebrew | `packaging/build-macos.sh` |
| Windows x64 | `icom-emu-<version>-win-x64.zip` | Windows + MSYS2 (UCRT64) | `packaging/build-windows.ps1` |

Each binary is **GPL-2.0-or-later** (QEMU + `qemu/patches/`); ship the
corresponding-source pointer the scripts generate alongside it.

## Linux (done on a glibc Linux host)

```sh
sudo apt install build-essential meson ninja-build git pkg-config \
                 libgtk-3-dev libglib2.0-dev libpixman-1-dev
packaging/build-linux.sh 0.1.0        # -> dist/icom-emu-0.1.0-linux-x86_64.tar.gz
```

Verify before release: the binary reports `gtk` under `-display help` and lists
`icom-ic7300` under `-M help`; the archive extracts and `bootstrap.sh` builds the
venv on a clean machine.

## macOS (must run on a Mac — do not cross-build)

`qemu/setup.sh` builds a native `qemu-system-arm` with Apple's clang (the
`poll-submillisecond` patch is there for macOS). `build-macos.sh` then assembles a
`.dmg`. The binary links against Homebrew libraries, so either bundle them with
`dylibbundler` (the script's default) or document `brew install gtk+3 glib pixman`
as a prerequisite. **Status: script written, not yet produced — needs a Mac.**

## Windows (must run on Windows — do not cross-build)

Build under MSYS2 UCRT64 (`pacman -S mingw-w64-ucrt-x86_64-{gtk3,qemu-deps,...}`),
then collect the binary and its UCRT64 DLLs into a `.zip` with `build-windows.ps1`.
**Status: script written, not yet produced — needs a Windows host.**

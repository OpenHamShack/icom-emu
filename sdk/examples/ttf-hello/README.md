# `ttf-hello`: text in the radio's own fonts

Five lines of text drawn with `hb/ttf.h`: Icom's proportional UI font at 32 and 18 px, Iwata's
half-width font at 48 px (a frequency) and 18 px, and a line of Japanese. Under them, the SDK's
built-in 5×7 font for comparison. Tap the X or press EXIT to quit.

```c
hb_ttf *big = hb_ttf_open(HB_TTF_UD, 32);
hb_ttf_text(c, big, 12, 10, "Hello from the IC-7300", HB_WHITE);
```

The text is drawn by the radio's own FreeType from the radio's own font files, at run time, into
the app's canvas; the SDK carries no font data. How, and why it's safe to do from an app:
[`sdk/api/display.md`](../../api/display.md), "Text in the radio's own fonts".

There's no screenshot in the repository, on purpose: the fonts belong to Iwata and Icom, and a
picture of them rendered is still their glyphs. Run the test below and look at
`scratch/homebrew/ttf/shots/1-ttf-hello.png`.

## Build, run, test

```
python3 sdk/loader/build.py
python3 sdk/tools/build_app.py --keep sdk/examples/ttf-hello/build/app \
    -o scratch/homebrew/TTF.BIN sdk/examples/ttf-hello/main.c
```

Copy `TTF.BIN` into `\homebrew\` on the card and pick **TTF** from SET > SD Card > Homebrew
Apps (`machines/ic7300/tools/homebrew_setup.py` puts it on the webpanel's card).

`test_emu.py` builds everything, boots the emulator, starts the app and checks the canvas pixel
by pixel against the layout the app reports: ink in each line's colour with anti-aliased edges,
each line as wide as `hb_ttf_width()` says, the 32 px text 32/18 the height of the 18 px text,
the half-width font fixed-pitch, nothing drawn elsewhere, and after X the heap exactly as full
as before the fonts were opened.

```
PATH=$PATH:/usr/sbin python3 sdk/examples/ttf-hello/test_emu.py     # build_sdcard.py needs sfdisk
```

# FUNCTION lamp

Build with:

```
python3 sdk/tools/build_app.py --keep sdk/examples/function-lamp/build -o scratch/LAMP.BIN sdk/examples/function-lamp/main.c
```

Put LAMP.BIN in `\homebrew`. Start it from the app picker, press EXIT to leave the
picker, then FUNCTION and the right page dot. Alternatively start it from LAMP on
MENU page 2, close MENU and open FUNCTION.

LAMP displays ON/OFF: tap to toggle; hold to reset it and open a popup. Its callback
can wait for OK while the main coroutine remains suspended. The app leaves input
available to the firmware. CLEAR ends it and removes its FUNCTION tiles and dots.
Nothing transmits. See [the API](../../api/function-tiles.md).

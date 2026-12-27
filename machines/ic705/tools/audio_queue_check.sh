#!/bin/sh
# Build and execute the same speaker queue audio.c uses; no firmware needed.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror -O2 "$here/audio_queue_check.c" -o "$work/check"
"$work/check"

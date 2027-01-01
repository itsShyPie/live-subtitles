#!/bin/bash
# Checks a built Mac app: both models, the window, and real system-sound capture.
set -uo pipefail
mkdir -p out "test folder"; ditto -x -k LiveSubtitles-macos.zip "test folder"
APP="$PWD/test folder/Live Subtitles.app"; BIN="$APP/Contents/MacOS/LiveSubtitles"; bad=0
sw_vers -productVersion; codesign --verify --deep --strict "$APP" || bad=1
say -o out/demo.wav --file-format=WAVE --data-format=LEI16@48000 "Good morning everyone, thanks for joining the quarterly planning call. [[slnc 1200]] Sarah, could you give us a quick update on the onboarding project? [[slnc 1500]]"
for m in accurate fast; do
  "$BIN" --headless --model $m --test-audio out/demo.wav > out/$m.txt 2>&1
  grep FINAL out/$m.txt; grep -qi "quarterly planning call" out/$m.txt && grep -qi "onboarding project" out/$m.txt || { echo "FAIL recognition $m"; tail -30 out/$m.txt; bad=1; }
done
echo "--- window"
open "$APP" --args --test-audio "$PWD/out/demo.wav"; sleep 9; screencapture -x out/window.png
pgrep -fl live_subtitles.py || { echo "FAIL window not running"; bad=1; }
pkill -f live_subtitles.py; sleep 2; pgrep -fl audio-capture && { echo "FAIL helper left running"; bad=1; }
LOG="$HOME/Library/Application Support/Live Subtitles/live_subtitles.log"; cat "$LOG"; grep -qE "Unhandled|UI error" "$LOG" && bad=1
echo "--- system sound"
"$BIN" --headless > out/capture.txt 2>&1 & sleep 7; afplay out/demo.wav; echo "afplay exit $?"; sleep 5
pkill -f live_subtitles.py; cat out/capture.txt
codesign --verify --deep --strict "$APP" && echo "app unchanged by running" || bad=1
if grep -qi "quarterly planning call" out/capture.txt; then echo "CAPTURE WORKS"; else echo "CAPTURE NOT PROVEN"; fi
exit $bad

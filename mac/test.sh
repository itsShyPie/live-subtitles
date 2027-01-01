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
cat > out/mouse.swift <<'SWIFT'
import CoreGraphics
import Foundation
// mouse left|right x y   or   mouse drag x y x2 y2
let a = CommandLine.arguments, n = a.dropFirst(2).map { Double($0)! }
func post(_ t: CGEventType, _ p: CGPoint, _ b: CGMouseButton) {
    CGEvent(mouseEventSource: nil, mouseType: t, mouseCursorPosition: p, mouseButton: b)!.post(tap: .cghidEventTap); usleep(120000)
}
let p = CGPoint(x: n[0], y: n[1]); post(.mouseMoved, p, .left)
if a[1] == "right" { post(.rightMouseDown, p, .right); post(.rightMouseUp, p, .right) }
else {
    post(.leftMouseDown, p, .left)
    var q = p
    if a[1] == "drag" { for i in 1...10 { q = CGPoint(x: n[0]+(n[2]-n[0])*Double(i)/10, y: n[1]+(n[3]-n[1])*Double(i)/10); post(.leftMouseDragged, q, .left) } }
    post(.leftMouseUp, q, .left)
}
SWIFT
swiftc out/mouse.swift -o out/mouse || bad=1
DATA="$HOME/Library/Application Support/Live Subtitles"; LOG="$DATA/live_subtitles.log"; rm -rf "$DATA"
open "$APP" --args --test-audio "$PWD/out/demo.wav"; sleep 11; screencapture -x out/1-window.png
pgrep -f live_subtitles.py >/dev/null || { echo "FAIL window not running"; bad=1; }
G=$(sed -n 's/.*Window //p' "$LOG" | tail -1); echo "geometry $G"
IFS='x+' read -r W H X Y <<< "$G"
out/mouse right $((X+150)) $((Y+50)); sleep 1; screencapture -x out/2-menu.png
osascript -e 'tell application "System Events" to key code 53'; sleep 1
out/mouse drag $((X+150)) $((Y+50)) $((X+150)) $((Y-150)); sleep 1
grep -o '"geometry": "[^"]*"' "$DATA/settings.json" || { echo "FAIL drag not saved"; bad=1; }
Y=$((Y-200))
open -a TextEdit "$PWD/LICENSE" || open -e LICENSE; sleep 3
osascript -e 'tell application "TextEdit" to activate' -e 'delay 1' -e 'tell application "System Events" to keystroke "f" using {control down, command down}'; sleep 4
screencapture -x out/3-fullscreen.png
out/mouse left $((X+W-24)) $((Y+21)); sleep 3
if pgrep -fl live_subtitles.py; then echo "FAIL close button"; screencapture -x out/4-close.png; bad=1; pkill -f live_subtitles.py; else echo "closes with the X"; fi
sleep 1; pgrep -fl audio-capture && { echo "FAIL helper left running"; bad=1; }
cat "$LOG"; grep -qE "Unhandled|UI error" "$LOG" && bad=1
echo "--- system sound"
"$BIN" --headless > out/capture.txt 2>&1 & sleep 7; afplay out/demo.wav; echo "afplay exit $?"; sleep 5
pkill -f live_subtitles.py; cat out/capture.txt
codesign --verify --deep --strict "$APP" && echo "app unchanged by running" || bad=1
if grep -qi "quarterly planning call" out/capture.txt; then echo "CAPTURE WORKS"; else echo "CAPTURE NOT PROVEN"; fi
exit $bad

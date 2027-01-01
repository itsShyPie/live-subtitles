# Live Subtitles

Real-time English subtitles for Microsoft Teams calls, or anything else playing on a Windows PC. Speech
is recognised on the computer itself, so no audio leaves it and there's no account to set up.

Personal project, started December 2026.

![The subtitle bar showing live text](docs/screenshot.png)

## Features

- An always-on-top subtitle bar you can move, resize and restyle
- Text appears in grey while someone is speaking and turns white once it's final
- Runs on an ordinary laptop processor, with no graphics card needed
- Two speech models, switching to the faster one if the computer can't keep up
- Optional timestamped transcripts

## Download and run

Needs Windows 10 or 11 (64-bit). It doesn't run on macOS or Linux.

1. Download `LiveSubtitles-windows.zip` from the [latest release](../../releases/latest).
2. Right-click the zip, choose **Extract All**, and open the extracted folder.
3. Double-click `Start Subtitles.bat`.

There's nothing to install and no admin rights are needed. The program isn't code-signed, so Windows may
warn you first; to run it anyway, choose **More info > Run anyway**. Some work laptops block it.

Right-click the bar for all the options. If nothing appears during a call, check which speaker Teams is
using (**Settings > Devices**) and pick the same one under **Listen to**.

## Good to know

- It hears your speakers or headphones, not your microphone, so your own voice isn't subtitled.
- It doesn't show who is speaking, and it makes mistakes, especially with overlapping voices or poor
  audio. Don't rely on it where accuracy is critical.
- Transcripts are saved to `Documents\Subtitles` by default. Turn this off with right-click >
  **Save transcript**. If you keep them, tell the other participants; the law may require it.

## How it works

- **Capture:** records what Windows is playing through WASAPI loopback and resamples it to 16 kHz.
- **Segmentation:** Silero VAD finds the pauses between sentences, so background noise doesn't hold a
  line open.
- **Recognition:** Whisper `small.en` or `base.en`, quantised to int8. Whisper normally pads every
  sentence to 30 seconds; giving it a shorter window made `small.en` about 3.5 times faster on the
  development PC, with the same text on a short synthetic test. Output that starts repeating itself is
  redone with the full window.

## Run from source

Needs Python 3.12 on Windows.

```bash
pip install -r requirements.txt
hf download Systran/faster-whisper-small.en --local-dir models/small.en
hf download Systran/faster-whisper-base.en --local-dir models/base.en
python app/live_subtitles.py
```

## Built with

Python, faster-whisper (CTranslate2), Silero VAD, PyAudioWPatch, NumPy, Tkinter

An AI coding agent (Claude) wrote the code.

## Licence

MIT, see [LICENSE](LICENSE). The download also includes other software under its own licences, listed in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). Not affiliated with Microsoft.

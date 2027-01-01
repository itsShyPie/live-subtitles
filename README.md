# Live Subtitles

Real-time English subtitles for Microsoft Teams calls, or anything else playing on a Windows PC or
Mac. Speech is recognised on the computer itself, so no audio leaves it and there's no account to set up.

Personal project, started December 2026.

![The subtitle bar showing live text](docs/screenshot.png)

## Features

- An always-on-top subtitle bar you can move, resize and restyle
- Text appears in grey while someone is speaking and turns white once it's final
- Runs on an ordinary laptop processor, with no graphics card needed
- Two speech models, switching to the faster one if the computer can't keep up
- Optional timestamped transcripts

## Download and run

Get the zip for your computer from the [latest release](../../releases/latest).

### Windows

Needs Windows 10 or 11 (64-bit).

1. Download `LiveSubtitles-windows.zip`, right-click it, choose **Extract All**, and open the folder.
2. Double-click `Start Subtitles.bat`.

There's nothing to install and no admin rights are needed. The program isn't code-signed, so Windows may
warn you first; to run it anyway, choose **More info > Run anyway**. Some work laptops block it.

If nothing appears during a call, check which speaker Teams is using (**Settings > Devices**) and pick the
same one under **Listen to** in the right-click menu.

### Mac (beta)

Needs an Apple silicon Mac (M1 or newer) with macOS 14 or later.

1. Download `LiveSubtitles-macos.zip`, open it, and drag **Live Subtitles** to your Applications folder.
2. Open it. macOS will block it the first time because the app isn't registered with Apple. To allow it,
   go to **System Settings > Privacy & Security**, scroll down and click **Open Anyway**.
3. When macOS asks, allow **Screen & System Audio Recording**, then quit and reopen the app. This is how
   it hears the call; it doesn't use or save the picture.

macOS may ask for that permission again from time to time. Tested automatically on macOS 15 and 26, but
not yet in a real Teams call on a Mac.

## Good to know

- Right-click the bar for all the options.
- It hears your speakers or headphones, not your microphone, so your own voice isn't subtitled.
- It doesn't show who is speaking, and it makes mistakes, especially with overlapping voices or poor
  audio. Don't rely on it where accuracy is critical.
- Transcripts are saved to `Documents\Subtitles` by default. Turn this off with right-click >
  **Save transcript**. If you keep them, tell the other participants; the law may require it.

## How it works

- **Capture:** WASAPI loopback on Windows; a small Swift helper using ScreenCaptureKit on macOS.
- **Segmentation:** Silero VAD finds the pauses between sentences, so background noise doesn't hold a
  line open.
- **Recognition:** Whisper `small.en` or `base.en`, quantised to int8. Whisper normally pads every
  sentence to 30 seconds; giving it a shorter window made `small.en` about 3.5 times faster on the
  development PC, with the same text on a short synthetic test. Output that starts repeating itself is
  redone with the full window.

## Run from source

On Windows, with Python 3.12:

```bash
pip install -r requirements.txt
hf download Systran/faster-whisper-small.en --local-dir models/small.en
hf download Systran/faster-whisper-base.en --local-dir models/base.en
python app/live_subtitles.py
```

On a Mac with Xcode's command-line tools, `bash mac/build.sh` builds the whole app into `dist/`.

## Built with

Python, faster-whisper (CTranslate2), Silero VAD, PyAudioWPatch, ScreenCaptureKit (Swift), NumPy, Tkinter

An AI coding agent (Claude) wrote the code.

## Licence

MIT, see [LICENSE](LICENSE). The download also includes other software under its own licences, listed in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). Not affiliated with
Microsoft or Apple.

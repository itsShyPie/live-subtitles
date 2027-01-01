"""
Live Subtitles - real-time subtitles for whatever is playing on this PC
(Teams, Zoom, YouTube, ...).

How it works
  1. Captures the sound going to your speakers/headphones (Windows WASAPI
     "loopback", so it hears the other people in the meeting, not your mic).
  2. Transcribes it locally with Whisper (faster-whisper on the CPU).
     Nothing is sent over the internet.
  3. Shows the text in a small always-on-top bar you can move and resize, and
     saves a timestamped transcript to Documents\\Subtitles.

Sound capture is the main platform-specific part: LoopbackCapture on Windows,
MacCapture (with the Swift helper in mac/) on macOS 14+.

On Windows, run with "Start Subtitles.bat". Options for testing:
  --test-audio FILE.wav   use a WAV file instead of the speakers
  --headless              no window, print subtitles to the console
  --threads N             CPU threads (simulate a slower laptop)
  --model fast|accurate   override the saved model choice
  --list-devices          list the audio outputs that can be captured
"""

import argparse
import ctypes
import datetime as dt
import json
import logging
import logging.handlers
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import types
import wave

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(APP_DIR)
MODELS_DIR = os.path.join(ROOT_DIR, "models")
IS_MAC = sys.platform == "darwin"
# A Mac app must not write inside itself, so its settings live in the Library.
DATA_DIR = (os.path.expanduser("~/Library/Application Support/Live Subtitles") if IS_MAC
            else ROOT_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
LOG_PATH = os.path.join(DATA_DIR, "live_subtitles.log")

# Everything needed is in the models folder: never call out to the internet.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import numpy as np  # noqa: E402

# faster-whisper imports PyAV only to read audio files, which this program never
# does. A placeholder lets us ship without PyAV and its bundled FFmpeg codecs.
sys.modules.setdefault("av", types.ModuleType("av"))

SAMPLE_RATE = 16000
MODELS = {"accurate": "small.en", "fast": "base.en"}
# Shortest audio window (s) each model is shown. Whisper normally pads every
# sentence to 30 s; shorter windows are much faster, and these minimums gave
# identical text in testing (base.en starts repeating itself below ~15 s).
MIN_WINDOW = {"accurate": 10.0, "fast": 15.0}

# Speech segmentation (seconds)
END_SILENCE = 0.6        # pause that ends a sentence/utterance
MAX_UTTERANCE = 12.0     # force a line break in very long monologues
MIN_SPEECH = 0.25        # ignore clicks and very short noises
PRE_ROLL = 0.3           # audio kept from before speech starts
PARTIAL_MIN_STEP = 0.7   # fastest refresh rate of the "live" line

# Whisper-on-silence hallucinations and sound tags to drop
HALLUCINATIONS = re.compile(
    r"(thanks? (you )?(so much )?for watching|subtitles? (by|created)|amara\.org|"
    r"please subscribe|like and subscribe|transcribed by|transcription by)",
    re.I,
)

log = logging.getLogger("subtitles")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def setup_logging(verbose=False):
    handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    if sys.stderr is not None:  # pythonw has no console
        log.addHandler(logging.StreamHandler(sys.stderr))
    log.setLevel(logging.DEBUG if verbose else logging.INFO)

    def excepthook(exc_type, exc, tb):
        log.critical("Unhandled error", exc_info=(exc_type, exc, tb))
    sys.excepthook = excepthook
    threading.excepthook = lambda a: log.critical(
        "Unhandled error in thread %s", a.thread, exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def documents_dir():
    if sys.platform == "win32":
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_PERSONAL = 5 -> the real Documents folder (also when moved to OneDrive)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return buf.value
    return os.path.join(os.path.expanduser("~"), "Documents")


TRANSCRIPT_DIR = os.path.join(documents_dir(), "Subtitles")

DEFAULT_SETTINGS = {
    "model": "accurate",       # "accurate" (small.en) or "fast" (base.en)
    "auto_fallback": True,     # switch to the fast model if the PC can't keep up
    "font_size": 26 if IS_MAC else 20,
    "opacity": 0.85,
    "save_transcript": True,
    "device": "",              # "" = follow the Windows default output
    "geometry": "",            # window size/position, remembered
    "cpu_threads": 0,          # 0 = automatic
}


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            settings.update({k: v for k, v in json.load(f).items() if k in DEFAULT_SETTINGS})
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("Could not read settings, using defaults")
    if settings["model"] not in MODELS:
        settings["model"] = DEFAULT_SETTINGS["model"]
    return settings


def save_settings(settings):
    try:
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    except Exception:
        log.exception("Could not save settings")


def clean_text(text):
    text = re.sub(r"[\[\(][^\]\)]*[\]\)]", " ", text)   # [Music], (laughs)
    text = text.replace("♪", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if not re.search(r"[A-Za-z0-9]", text) or HALLUCINATIONS.search(text):
        return ""
    return text


def looks_repetitive(text):
    """Detect Whisper's 'stuck' output: the same sentence or phrase over and over."""
    import zlib
    raw = text.encode("utf-8")
    if len(raw) > 40 and len(raw) / len(zlib.compress(raw)) > 2.0:
        return True
    sentences = [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 8]
    if any(a == b for a, b in zip(sentences, sentences[1:])):
        return True
    words = re.findall(r"[\w']+", text.lower())
    for n in range(2, 8):                     # same 2-7 word phrase 3x in a row
        for i in range(len(words) - 3 * n + 1):
            if words[i:i + n] == words[i + n:i + 2 * n] == words[i + 2 * n:i + 3 * n]:
                return True
    return False


class Resampler:
    """Streaming resampler to 16 kHz mono float32 (windowed-sinc, numpy only)."""

    def __init__(self, rate_in):
        self.rate_in = rate_in
        g = math.gcd(rate_in, SAMPLE_RATE)
        self.up, self.down = SAMPLE_RATE // g, rate_in // g
        cutoff = 0.92 * min(1.0, SAMPLE_RATE / rate_in)      # relative to input Nyquist
        self.half = int(math.ceil(16 / cutoff))
        k = np.arange(-self.half + 1, self.half + 1)
        # One filter per fractional position between two input samples
        t = k[None, :] - np.arange(self.up)[:, None] / self.up
        h = np.sinc(cutoff * t) * (0.5 + 0.5 * np.cos(np.pi * np.clip(t / self.half, -1, 1)))
        self.filters = (h / h.sum(axis=1, keepdims=True)).astype(np.float32)
        self.offsets = k + self.half - 1
        self.buf = np.zeros(self.half - 1, np.float32)       # history before the first sample
        self.pos = 0                                         # next output, in 1/up input samples

    def __call__(self, mono):
        if self.rate_in == SAMPLE_RATE:
            return mono.astype(np.float32, copy=False)
        out = [self._block(mono[i:i + self.rate_in]) for i in range(0, len(mono), self.rate_in)]
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def _block(self, x):
        self.buf = np.concatenate([self.buf, x.astype(np.float32, copy=False)])
        last = (len(self.buf) - 2 * self.half + 1) * self.up     # first position lacking input
        pos = np.arange(self.pos, max(self.pos, last), self.down)
        if not pos.size:
            return np.zeros(0, np.float32)
        base, phase = pos // self.up, pos % self.up
        y = np.einsum("ij,ij->i", self.buf[base[:, None] + self.offsets], self.filters[phase])
        nxt = int(pos[-1]) + self.down
        drop = min(nxt // self.up, len(self.buf))
        self.buf = self.buf[drop:]
        self.pos = nxt - drop * self.up
        return y.astype(np.float32, copy=False)


# --------------------------------------------------------------------------- #
# Audio sources
# --------------------------------------------------------------------------- #

class LoopbackCapture:
    """Records what Windows plays on an output device (WASAPI loopback).

    This is the only Windows-specific part of the program.
    """

    def __init__(self, on_audio, on_status, device_hint=""):
        self.on_audio = on_audio      # called with float32 16 kHz mono chunks
        self.on_status = on_status    # called with ("audio", name or None)
        self.device_hint = device_hint
        self.device_name = None
        self.last_packet = 0.0
        self._pa = None
        self._stream = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # -- device handling --------------------------------------------------- #
    def list_devices(self):
        import pyaudiowpatch as pyaudio
        with self._lock:
            pa = self._pa or pyaudio.PyAudio()
            try:
                return [d["name"].replace(" [Loopback]", "")
                        for d in pa.get_loopback_device_info_generator()]
            finally:
                if pa is not self._pa:
                    pa.terminate()

    def _pick_device(self, pa):
        import pyaudiowpatch as pyaudio
        loopbacks = list(pa.get_loopback_device_info_generator())
        if not loopbacks:
            return None
        if self.device_hint:
            for d in loopbacks:
                if self.device_hint.lower() in d["name"].lower():
                    return d
        try:
            idx = pa.get_host_api_info_by_type(pyaudio.paWASAPI)["defaultOutputDevice"]
            if idx >= 0:
                default_name = pa.get_device_info_by_index(idx)["name"]
                for d in loopbacks:
                    if d["name"].startswith(default_name):
                        return d
        except Exception:
            log.debug("No default output device", exc_info=True)
        return loopbacks[0]

    def _close_locked(self):
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                log.debug("Error closing stream", exc_info=True)
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                log.debug("Error terminating PyAudio", exc_info=True)
            self._pa = None

    def _open(self):
        """(Re)open the capture stream. Returns the device name or None."""
        import pyaudiowpatch as pyaudio
        with self._lock:
            self._close_locked()
            self._pa = pyaudio.PyAudio()      # fresh scan picks up new devices
            dev = self._pick_device(self._pa)
            if dev is None:
                return None
            channels = max(1, int(dev["maxInputChannels"]))
            rate = int(dev["defaultSampleRate"])
            resampler = Resampler(rate)

            def callback(in_data, frame_count, time_info, status):
                try:
                    self.last_packet = time.monotonic()
                    x = np.frombuffer(in_data, dtype=np.float32)
                    if channels > 1:
                        x = x.reshape(-1, channels).mean(axis=1)
                    y = resampler(x)
                    if y.size:
                        self.on_audio(y)
                except Exception:
                    log.exception("Audio callback error")
                return (None, pyaudio.paContinue)

            self._stream = self._pa.open(
                format=pyaudio.paFloat32, channels=channels, rate=rate, input=True,
                input_device_index=dev["index"], frames_per_buffer=int(rate * 0.05),
                stream_callback=callback)
            self._stream.start_stream()
            self.last_packet = time.monotonic()
            return dev["name"].replace(" [Loopback]", "")

    def restart(self):
        try:
            name = self._open()
        except Exception as e:
            log.warning("Could not open audio device: %s", e)
            name = None
        if name != self.device_name:
            log.info("Audio source: %s", name or "none")
        self.device_name = name
        self.on_status("audio", name)

    # -- lifecycle --------------------------------------------------------- #
    def start(self):
        threading.Thread(target=self._watchdog, name="audio-watchdog", daemon=True).start()

    def _watchdog(self):
        self.restart()
        while not self._stop.wait(2.0):
            stream_ok = self._stream is not None and self._stream.is_active()
            quiet_for = time.monotonic() - self.last_packet
            # Windows sends no data while nothing is playing. If it has been quiet
            # for a while, re-scan: headphones may have been plugged in, or the
            # default device changed. Harmless otherwise.
            if not stream_ok or quiet_for > 5.0:
                self.restart()

    def stop(self):
        self._stop.set()
        with self._lock:
            self._close_locked()


class MacCapture:
    """Records what this Mac is playing, through the Swift helper in mac/."""

    PERMISSION = ("Allow Live Subtitles under System Settings > Privacy & Security > "
                  "Screen & System Audio Recording, then reopen it")

    def __init__(self, on_audio, on_status, device_hint=""):
        self.on_audio = on_audio
        self.on_status = on_status
        self.device_hint = ""            # macOS captures all sound; nothing to choose
        self.device_name = None
        self._proc = None
        self._stop = threading.Event()
        self.helper = os.path.join(os.path.dirname(ROOT_DIR), "MacOS", "audio-capture")

    def list_devices(self):
        return []

    def restart(self):
        proc = self._proc
        if proc is not None:
            proc.terminate()             # the capture loop starts a new one

    def start(self):
        threading.Thread(target=self._run, name="mac-capture", daemon=True).start()

    def _run(self):
        args = [self.helper]
        while not self._stop.is_set():
            try:
                problem = self._capture(args)
            except OSError as e:
                problem = f"Could not start sound capture: {e}"
            if self._stop.is_set():
                break
            if problem:
                log.warning("Sound capture: %s", problem)
                self.device_name = None
                self.on_status("audio", None, problem)
            args = [self.helper, "--no-prompt"]      # only ask for permission once
            self._stop.wait(3.0)

    def _capture(self, args):
        proc = self._proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        first = proc.stderr.readline().decode("utf-8", "replace").strip()
        if first == "READY":
            self.device_name = "this Mac"
            log.info("Audio source: this Mac")
            self.on_status("audio", self.device_name)
            while True:
                data = proc.stdout.read(3200)        # 50 ms of 16 kHz float32
                if len(data) < 3200:
                    break
                self.on_audio(np.frombuffer(data, dtype=np.float32))
            first = proc.stderr.readline().decode("utf-8", "replace").strip()
        code = proc.wait()
        return self.PERMISSION if code == 3 else (first or f"Sound capture stopped ({code})")

    def stop(self):
        self._stop.set()
        if self._proc is not None:
            self._proc.terminate()


class FileSource:
    """Plays a WAV file into the transcriber in real time (for testing)."""

    def __init__(self, path, on_audio, on_status):
        self.path = path
        self.on_audio = on_audio
        self.on_status = on_status
        self.device_name = os.path.basename(path)
        self.device_hint = ""
        self.finished = threading.Event()

    def list_devices(self):
        return [self.device_name]

    def restart(self):
        pass

    def start(self):
        threading.Thread(target=self._run, name="file-source", daemon=True).start()

    def _run(self):
        with wave.open(self.path, "rb") as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            raw = w.readframes(w.getnframes())
        if width != 2:
            raise ValueError("Test WAV must be 16-bit PCM")
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            x = x.reshape(-1, channels).mean(axis=1)
        audio = Resampler(rate)(x)
        self.on_status("audio", self.device_name)
        step = int(0.05 * SAMPLE_RATE)
        t0 = time.monotonic()
        for i in range(0, len(audio), step):
            self.on_audio(audio[i:i + step])
            delay = t0 + (i + step) / SAMPLE_RATE - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        self.finished.set()

    def stop(self):
        pass


# --------------------------------------------------------------------------- #
# Speech recognition
# --------------------------------------------------------------------------- #

class Transcriber(threading.Thread):
    """Cuts the audio into utterances and transcribes them with Whisper.

    While someone speaks, the current utterance is re-transcribed every
    ~second and shown as a live (grey) line. When they pause, it is transcribed
    once more and committed as a final (white) line.
    """

    def __init__(self, settings, ui_queue):
        super().__init__(name="transcriber", daemon=True)
        self.settings = settings
        self.ui_q = ui_queue
        self.audio_q = queue.Queue()
        self.stop_event = threading.Event()
        self.paused = False
        self.requested_model = settings["model"]
        self.model = None
        self.model_key = None
        self.final_beam = 3
        self.final_costs = []
        self.history = ""
        self.busy = False

    # -- called from other threads ------------------------------------------ #
    def feed(self, chunk):
        if not self.paused:
            self.audio_q.put(chunk)

    def idle(self):
        return not self.busy and self.audio_q.empty()

    def post(self, kind, *args):
        self.ui_q.put((kind,) + args)

    # -- model ---------------------------------------------------------------- #
    def threads(self):
        # Whisper on the CPU stops getting faster beyond ~4 threads; leave the
        # rest of the processor for Teams.
        return int(self.threads_override or self.settings.get("cpu_threads")
                   or min(4, max(2, (os.cpu_count() or 4) // 2)))

    threads_override = 0

    def load_model(self, key):
        from faster_whisper import WhisperModel
        from faster_whisper.tokenizer import Tokenizer
        from faster_whisper.transcribe import get_suppressed_tokens
        name = MODELS[key]
        path = os.path.join(MODELS_DIR, name)
        if not os.path.isfile(os.path.join(path, "model.bin")):
            raise FileNotFoundError(f"Model files missing: {path}")
        self.post("status", f"Loading speech model ({name})…")
        t = time.monotonic()
        model = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=self.threads())
        self.tokenizer = Tokenizer(model.hf_tokenizer, model.model.is_multilingual,
                                   task="transcribe", language="en")
        self.suppress = get_suppressed_tokens(self.tokenizer, [-1])
        self.model, self.model_key = model, key
        self.transcribe(np.zeros(SAMPLE_RATE, np.float32), final=False, check_vad=False)  # warm-up
        self.final_costs = []
        self.final_beam = 3
        log.info("Loaded %s with %d CPU threads in %.1fs", name, self.threads(), time.monotonic() - t)
        self.post("ready", key)

    def has_speech(self, audio):
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        try:
            stamps = get_speech_timestamps(audio, VadOptions(
                min_speech_duration_ms=150, min_silence_duration_ms=300, speech_pad_ms=100))
        except Exception:
            log.exception("VAD failed")
            return True
        return sum(s["end"] - s["start"] for s in stamps) / SAMPLE_RATE >= 0.2

    def trailing_nonspeech(self, tail):
        """Seconds of non-speech at the end of `tail` (voice detector, so fans,
        hum and music don't count as talking)."""
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        try:
            stamps = get_speech_timestamps(tail, VadOptions(
                min_speech_duration_ms=100, min_silence_duration_ms=100, speech_pad_ms=30))
        except Exception:
            log.exception("VAD failed")
            return 0.0
        end = stamps[-1]["end"] if stamps else 0
        return (len(tail) - end) / SAMPLE_RATE

    def transcribe(self, audio, final, check_vad=True):
        """Transcribe one utterance. Returns "" for no speech, None if unusable."""
        if check_vad and not self.has_speech(audio):
            return ""
        prompt = (self.tokenizer.encode(" " + self.history[-200:].strip()) if self.history else [])
        beam = self.final_beam if final else 1
        # Fast path: let Whisper look only at the real audio (plus padding)
        # instead of a full 30 s window - about 3-5x faster on a CPU.
        text = self._decode(audio, beam, MIN_WINDOW[self.model_key], prompt)
        if text is None and final:
            text = self._decode(audio, beam, 30.0, [])       # careful full-window retry
        if text is None:
            return None if not final else ""
        return clean_text(text)

    def _decode(self, audio, beam, min_window, prompt_tokens):
        import ctranslate2
        m = self.model
        dur = len(audio) / SAMPLE_RATE
        frames = int(round(min(30.0, max(dur + 2.0, min_window)) * 100))
        frames += frames % 2
        f = m.feature_extractor(audio)
        feats = np.zeros((1, f.shape[0], frames), np.float32)
        k = min(frames, f.shape[1])
        feats[0, :, :k] = f[:, :k]
        enc = m.model.encode(ctranslate2.StorageView.from_array(feats))
        prompt = m.get_prompt(self.tokenizer, prompt_tokens, without_timestamps=True)
        max_new = min(440 - len(prompt), int(dur * 7) + 10)
        r = m.model.generate(
            enc, [prompt], beam_size=beam, patience=1, max_length=len(prompt) + max_new,
            return_scores=True, return_no_speech_prob=True, suppress_blank=True,
            suppress_tokens=self.suppress)[0]
        tokens = r.sequences_ids[0]
        text = self.tokenizer.decode(tokens).strip()
        avg_logprob = r.scores[0] * len(tokens) / (len(tokens) + 1)
        if r.no_speech_prob > 0.6 and avg_logprob < -1.0:
            return ""                      # Whisper thinks this isn't speech
        if len(tokens) >= max_new or looks_repetitive(text):
            log.debug("Repetitive output (window %.0fs): %s", frames / 100, text[:120])
            return None
        return text

    def check_speed(self, cost):
        """Keep up on slower laptops: cheaper decoding first, then the fast model."""
        self.final_costs = (self.final_costs + [cost])[-4:]
        if len(self.final_costs) < 3:
            return
        avg = sum(self.final_costs) / len(self.final_costs)
        if self.final_beam > 1 and avg > 1.0:
            self.final_beam = 1
            self.final_costs = []
            log.info("Slow PC (%.1fs per line): using greedy decoding", avg)
        elif (self.final_beam == 1 and avg > 1.5 and self.model_key == "accurate"
              and self.settings.get("auto_fallback", True)):
            log.info("Slow PC (%.1fs per line): switching to the fast model", avg)
            self.requested_model = "fast"
            self.post("model", "fast")
            self.post("notice", "Switched to the fast model so subtitles keep up on this computer")

    # -- main loop -------------------------------------------------------------- #
    def run(self):
        try:
            self.load_model(self.requested_model)
        except Exception as e:
            log.exception("Model load failed")
            self.post("error", f"Could not load the speech model: {e}")
            return

        pre_roll = np.zeros(0, np.float32)
        chunks, in_speech = [], False
        speech_sec = silence_sec = trail_sec = 0.0
        noise = 0.002
        last_tick = last_partial = last_vad = time.monotonic()
        partial_cost = vad_quiet = 0.0
        utt_start = None

        while not self.stop_event.is_set():
            if self.requested_model != self.model_key and not in_speech:
                try:
                    self.load_model(self.requested_model)
                except Exception as e:
                    log.exception("Model switch failed")
                    self.post("error", f"Could not load the speech model: {e}")
                    self.requested_model = self.model_key

            try:
                chunk = self.audio_q.get(timeout=0.1)
            except queue.Empty:
                chunk = None
            if self.paused:
                chunks, in_speech, pre_roll = [], False, np.zeros(0, np.float32)
                last_tick = time.monotonic()
                continue
            now = time.monotonic()

            if chunk is not None and chunk.size:
                rms = float(np.sqrt(np.mean(chunk * chunk)))
                dur = chunk.size / SAMPLE_RATE
                if rms > max(0.004, noise * 3.0):
                    if not in_speech:
                        in_speech = True
                        chunks = [pre_roll] if pre_roll.size else []
                        speech_sec = vad_quiet = 0.0
                        utt_start = dt.datetime.now() - dt.timedelta(seconds=pre_roll.size / SAMPLE_RATE)
                        last_partial = last_vad = now
                    chunks.append(chunk)
                    speech_sec += dur
                    silence_sec = trail_sec = 0.0
                else:
                    noise = min(0.05, max(0.0005, 0.97 * noise + 0.03 * rms))
                    if in_speech:
                        chunks.append(chunk)
                        silence_sec += dur
                        trail_sec += dur
                    else:
                        pre_roll = np.concatenate([pre_roll, chunk])[-int(PRE_ROLL * SAMPLE_RATE):]
            elif in_speech and chunk is None:
                silence_sec += now - last_tick   # nothing playing at all = silence
            last_tick = now

            if not in_speech:
                continue

            utt_sec = sum(c.size for c in chunks) / SAMPLE_RATE
            if silence_sec < END_SILENCE and now - last_vad >= 0.25:
                # Loud but not speech (background noise, music)? Ask the voice detector.
                vad_quiet = self.trailing_nonspeech(tail_audio(chunks, 1.2))
                last_vad = time.monotonic()
            ended = silence_sec >= END_SILENCE or vad_quiet >= END_SILENCE
            if ended or utt_sec >= MAX_UTTERANCE:
                audio = np.concatenate(chunks)
                rest = np.zeros(0, np.float32)
                if ended:
                    trail = max(trail_sec, vad_quiet if silence_sec < END_SILENCE else 0.0)
                    keep = len(audio) - int(max(0.0, trail - 0.25) * SAMPLE_RATE)
                    audio = audio[:max(keep, 1)]
                else:
                    audio, rest = split_at_quietest(audio)
                if speech_sec >= MIN_SPEECH:
                    self.finalize(audio, utt_start)
                else:
                    self.post("partial", "")
                vad_quiet = 0.0
                if rest.size:
                    chunks, speech_sec = [rest], rest.size / SAMPLE_RATE
                    utt_start = dt.datetime.now() - dt.timedelta(seconds=speech_sec)
                    silence_sec = trail_sec = 0.0
                else:
                    chunks, in_speech = [], False
                    pre_roll = np.zeros(0, np.float32)
                last_partial = time.monotonic()
                continue

            backlog = self.audio_q.qsize() * 0.05
            step = max(PARTIAL_MIN_STEP, partial_cost * 2.0)
            if now - last_partial >= step and utt_sec >= 0.8 and backlog < 0.5:
                audio = np.concatenate(chunks)
                chunks = [audio]
                self.busy = True
                t = time.monotonic()
                text = self.transcribe(audio, final=False)
                partial_cost = time.monotonic() - t
                self.busy = False
                last_partial = time.monotonic()
                if text:
                    self.post("partial", text)

    def finalize(self, audio, started):
        self.busy = True
        t = time.monotonic()
        text = self.transcribe(audio, final=True)
        cost = time.monotonic() - t
        self.busy = False
        log.debug("final %.1fs audio in %.2fs: %s", len(audio) / SAMPLE_RATE, cost, text)
        if text:
            self.history = (self.history + " " + text).strip()[-400:]
            self.post("final", text, started or dt.datetime.now())
            self.check_speed(cost)
        else:
            self.post("partial", "")


def tail_audio(chunks, seconds):
    need, out, total = int(seconds * SAMPLE_RATE), [], 0
    for c in reversed(chunks):
        out.append(c)
        total += c.size
        if total >= need:
            break
    return np.concatenate(out[::-1])[-need:] if out else np.zeros(0, np.float32)


def split_at_quietest(audio, search_sec=4.0, win_sec=0.1):
    """Split a too-long utterance at its quietest moment near the end."""
    n, win = len(audio), int(win_sec * SAMPLE_RATE)
    start = max(n // 2, n - int(search_sec * SAMPLE_RATE))
    best_e, best_i = None, n
    for i in range(start, n - win, win // 2):
        e = float(np.mean(audio[i:i + win] ** 2))
        if best_e is None or e < best_e:
            best_e, best_i = e, i + win // 2
    return audio[:best_i], audio[best_i:]


# --------------------------------------------------------------------------- #
# Subtitle window
# --------------------------------------------------------------------------- #

UI_FONT = "Helvetica Neue" if IS_MAC else "Segoe UI"
SMALL = 12 if IS_MAC else 9
BG = "#141414"
FG_FINAL = "#ffffff"
FG_LIVE = "#a9b8c8"
FG_DIM = "#8a8a8a"


def mac_float_over_everything():
    """Keep the bar above full-screen apps on every desktop, without a Dock icon."""
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    ptr = ctypes.c_void_p
    for f in (objc.objc_getClass, objc.sel_registerName):
        f.restype, f.argtypes = ptr, [ctypes.c_char_p]

    def send(obj, name, *args, types=(), result=ptr):
        call = ctypes.CFUNCTYPE(result, ptr, ptr, *types)(("objc_msgSend", objc))
        return call(obj, objc.sel_registerName(name), *args)

    app = send(objc.objc_getClass(b"NSApplication"), b"sharedApplication")
    if send(app, b"activationPolicy", result=ctypes.c_long) != 1:
        send(app, b"setActivationPolicy:", 1, types=(ctypes.c_long,), result=ctypes.c_bool)
    windows = send(app, b"windows")
    for i in range(send(windows, b"count", result=ctypes.c_ulong)):
        w = send(windows, b"objectAtIndex:", i, types=(ctypes.c_ulong,))
        # canJoinAllSpaces | fullScreenAuxiliary; level 25 = above normal windows
        send(w, b"setCollectionBehavior:", 1 | 256, types=(ctypes.c_ulong,), result=None)
        send(w, b"setLevel:", 25, types=(ctypes.c_long,), result=None)


class SubtitleWindow:
    def __init__(self, settings, transcriber, source, ui_queue):
        import tkinter as tk
        self.tk = tk
        self.settings = settings
        self.transcriber = transcriber
        self.source = source
        self.ui_q = ui_queue
        self.finals, self.partial = [], ""
        self.model_key, self.audio_name, self.audio_problem = None, None, None
        self.error, self.notice, self.notice_until = None, None, 0.0
        self.transcript = None

        root = self.root = tk.Tk()
        root.title("Live Subtitles")
        if not IS_MAC:           # on a Mac this only works once the window exists
            root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.0 if IS_MAC else settings["opacity"])
        root.configure(bg=BG)
        root.report_callback_exception = lambda *a: log.error("UI error", exc_info=a)

        frame = tk.Frame(root, bg=BG, padx=14, pady=6)
        frame.pack(fill="both", expand=True)
        header = tk.Frame(frame, bg=BG)
        header.pack(fill="x")
        self.status = tk.Label(header, text="Starting…", fg=FG_DIM, bg=BG,
                               font=(UI_FONT, SMALL), anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        close = tk.Label(header, text="✕", fg=FG_DIM, bg=BG, font=(UI_FONT, SMALL + 1), cursor="hand2")
        close.pack(side="right", padx=(8, 0))
        close.bind("<Button-1>", lambda e: self.quit())
        menu_btn = tk.Label(header, text="☰", fg=FG_DIM, bg=BG, font=(UI_FONT, SMALL + 1), cursor="hand2")
        menu_btn.pack(side="right")
        menu_btn.bind("<Button-1>", self.show_menu)

        import tkinter.font as tkfont
        self.font = tkfont.Font(root=root, family=UI_FONT, size=settings["font_size"])
        self.text = tk.Text(frame, bg=BG, fg=FG_FINAL, wrap="none", height=2, width=10, bd=0,
                            highlightthickness=0, padx=0, pady=2, cursor="fleur",
                            font=self.font, spacing1=2)
        self.text.pack(fill="x", anchor="n")
        self._lines = 2
        root.bind("<Configure>", lambda e: self._fit_lines() if e.widget is root else None)
        self.text.tag_configure("final", foreground=FG_FINAL)
        self.text.tag_configure("live", foreground=FG_LIVE)
        self.text.tag_configure("hint", foreground=FG_DIM)

        grip = tk.Label(root, text="◢", fg="#4a4a4a", bg=BG, font=(UI_FONT, SMALL), cursor="sizing" if IS_MAC else "size_nw_se")
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.bind("<ButtonPress-1>", self._start_resize)
        grip.bind("<B1-Motion>", self._do_resize)
        grip.bind("<ButtonRelease-1>", lambda e: self._remember_geometry())

        for w in (frame, header, self.status, self.text):
            w.bind("<ButtonPress-1>", self._start_move)
            w.bind("<B1-Motion>", self._do_move)
            w.bind("<ButtonRelease-1>", lambda e: (self._remember_geometry(), "break")[1])
        for w in (frame, header, self.status, self.text, grip, menu_btn):
            w.bind("<Button-3>", self.show_menu)
            if IS_MAC:                   # right-click is button 2 in Tk 8 on a Mac
                w.bind("<Button-2>", self.show_menu)
                w.bind("<Control-Button-1>", self.show_menu)
        self.text.bind("<Double-Button-1>", lambda e: "break")
        self.text.bind("<Triple-Button-1>", lambda e: "break")

        self._build_menu()
        self._place_window()
        self.render()
        self.update_status()
        if IS_MAC:
            root.after(300, self._mac_borderless)
        root.after(50, self._poll)
        root.after(500 if IS_MAC else 2000, self._keep_on_top)

    # -- layout ----------------------------------------------------------------- #
    def _chrome_height(self):
        import tkinter.font as tkfont
        return tkfont.Font(family=UI_FONT, size=SMALL).metrics("linespace") + (28 if IS_MAC else 22)

    def _line_height(self, size=None):
        import tkinter.font as tkfont
        f = tkfont.Font(family=UI_FONT, size=size or self.settings["font_size"])
        return f.metrics("linespace") + 2

    def _fit_lines(self):
        """Show only whole lines of text (no half-cut line at the top)."""
        lines = max(1, (self.root.winfo_height() - self._chrome_height()) // self._line_height())
        if lines != self._lines:
            self._lines = lines
            self.text.configure(height=lines)
        self.root.after_idle(self.render)       # width may have changed: re-wrap

    def _mac_borderless(self):
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.update_idletasks()
        mac_float_over_everything()      # must come before showing it, or full-screen apps hide it
        self.root.deiconify()
        self._place_window()
        self.root.attributes("-alpha", self.settings["opacity"])
        self.root.after(500, lambda: log.info("Window %s", self.root.geometry()))

    def _place_window(self):
        g = self.settings.get("geometry")
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if g and re.fullmatch(r"\d+x\d+[+-]-?\d+[+-]-?\d+", g):
            w, h, x, y = map(int, re.findall(r"-?\d+", g))
            if -w // 2 < x < sw - 50 and 0 <= y < sh - 30:   # still on screen
                self.root.geometry(g)
                return
        w = min(1100, int(sw * 0.6))
        h = self._chrome_height() + 2 * self._line_height()
        self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{sh - h - 120}")

    def _start_move(self, e):
        self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())
        return "break"

    def _do_move(self, e):
        dx, dy = self._drag
        self.root.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")
        return "break"

    def _start_resize(self, e):
        self._resize = (e.x_root, e.y_root, self.root.winfo_width(), self.root.winfo_height())
        return "break"

    def _do_resize(self, e):
        x0, y0, w0, h0 = self._resize
        w = max(320, w0 + e.x_root - x0)
        h = max(self._chrome_height() + self._line_height(), h0 + e.y_root - y0)
        self.root.geometry(f"{w}x{h}")
        self.render()
        return "break"

    def _remember_geometry(self):
        self.settings["geometry"] = self.root.geometry()
        save_settings(self.settings)

    def _keep_on_top(self):
        self.root.attributes("-topmost", True)
        if IS_MAC:
            mac_float_over_everything()
        self.root.after(2000, self._keep_on_top)

    # -- menu ------------------------------------------------------------------- #
    def _build_menu(self):
        tk = self.tk
        m = self.menu = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Pause", command=self.toggle_pause)
        m.add_separator()
        m.add_command(label="Larger text", command=lambda: self.change_font(2))
        m.add_command(label="Smaller text", command=lambda: self.change_font(-2))
        self.opacity_var = tk.DoubleVar(value=self.settings["opacity"])
        om = tk.Menu(m, tearoff=0)
        for pct in (100, 85, 70, 50):
            om.add_radiobutton(label=f"{pct}%", value=pct / 100, variable=self.opacity_var,
                               command=self.change_opacity)
        m.add_cascade(label="Background opacity", menu=om)
        self.model_var = tk.StringVar(value=self.settings["model"])
        mm = tk.Menu(m, tearoff=0)
        mm.add_radiobutton(label="Accurate (small.en)", value="accurate", variable=self.model_var,
                           command=self.change_model)
        mm.add_radiobutton(label="Fast, for slower laptops (base.en)", value="fast",
                           variable=self.model_var, command=self.change_model)
        m.add_cascade(label="Speech model", menu=mm)
        self.device_var = tk.StringVar(value=self.settings["device"])
        self.audio_menu = tk.Menu(m, tearoff=0)
        m.add_cascade(label="Listen to", menu=self.audio_menu)
        m.add_separator()
        self.save_var = tk.BooleanVar(value=self.settings["save_transcript"])
        m.add_checkbutton(label="Save transcript", variable=self.save_var,
                          command=self.change_save)
        m.add_command(label="Open transcripts folder", command=self.open_transcripts)
        m.add_command(label="Clear subtitles", command=self.clear)
        m.add_separator()
        m.add_command(label="Quit", command=self.quit)

    def _fill_audio_menu(self):
        am = self.audio_menu
        am.delete(0, "end")
        am.add_radiobutton(label="Everything playing on this Mac" if IS_MAC else "Windows default output", value="", variable=self.device_var,
                           command=self.change_device)
        try:
            names = self.source.list_devices()
        except Exception:
            log.exception("Could not list devices")
            names = []
        if names:
            am.add_separator()
        for name in names:
            am.add_radiobutton(label=name, value=name, variable=self.device_var,
                               command=self.change_device)

    def show_menu(self, e):
        self._fill_audio_menu()
        self.menu.entryconfigure(0, label="Resume" if self.transcriber.paused else "Pause")
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()
        return "break"

    def toggle_pause(self):
        self.transcriber.paused = not self.transcriber.paused
        if self.transcriber.paused:
            self.partial = ""
            self.render()
        self.update_status()

    def change_font(self, delta):
        old = self.settings["font_size"]
        new = min(48, max(10, old + delta))
        if new == old:
            return
        lines = max(1, round((self.root.winfo_height() - self._chrome_height()) / self._line_height(old)))
        self.settings["font_size"] = new
        self.font.configure(size=new)
        self.root.geometry(f"{self.root.winfo_width()}x{self._chrome_height() + lines * self._line_height(new)}")
        self.render()
        self.root.after(100, self._remember_geometry)

    def change_opacity(self):
        self.settings["opacity"] = self.opacity_var.get()
        self.root.attributes("-alpha", self.settings["opacity"])
        save_settings(self.settings)

    def change_model(self):
        self.settings["model"] = self.model_var.get()
        save_settings(self.settings)
        self.transcriber.requested_model = self.settings["model"]

    def change_device(self):
        self.settings["device"] = self.device_var.get()
        save_settings(self.settings)
        self.source.device_hint = self.settings["device"]
        threading.Thread(target=self.source.restart, daemon=True).start()

    def change_save(self):
        self.settings["save_transcript"] = self.save_var.get()
        save_settings(self.settings)
        if not self.settings["save_transcript"] and self.transcript:
            self.transcript.close()
            self.transcript = None

    def open_transcripts(self):
        os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
        if IS_MAC:
            subprocess.Popen(["open", TRANSCRIPT_DIR])
        else:
            os.startfile(TRANSCRIPT_DIR)

    def clear(self):
        self.finals, self.partial = [], ""
        self.render()

    # -- display ---------------------------------------------------------------- #
    def render(self):
        """Word-wrap the text ourselves and show exactly the last N lines,
        newest line always at the bottom."""
        words = [(w, "final") for w in " ".join(self.finals[-12:]).split()]
        words += [(w, "live") for w in self.partial.split()]
        if not words:
            words = [(w, "hint") for w in "Subtitles will appear here when someone speaks.".split()]
        font = self.font
        width = max(100, self.text.winfo_width() - 6)
        space = font.measure(" ")
        lines, cur, cur_w = [], [], 0
        for word, tag in words:
            w = font.measure(word)
            if cur and cur_w + space + w > width:
                lines.append(cur)
                cur, cur_w = [], 0
            cur_w += (space if cur else 0) + w
            cur.append((word, tag))
        if cur:
            lines.append(cur)
        n = max(1, self._lines)
        lines = [[]] * (n - len(lines)) + lines[-n:]
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        for i, line in enumerate(lines):
            for j, (word, tag) in enumerate(line):
                t.insert("end", (" " if j else "") + word, tag)
            if i < len(lines) - 1:
                t.insert("end", "\n")
        t.configure(state="disabled")
        t.yview_moveto(0.0)

    def update_status(self):
        if self.error:
            text, colour = self.error, "#ff8a80"
        elif self.notice and time.monotonic() < self.notice_until:
            text, colour = self.notice, "#ffd180"
        elif self.model_key is None:
            text, colour = self.status.cget("text"), FG_DIM
        elif self.transcriber.paused:
            text, colour = "⏸  Paused  (right-click → Resume)", "#ffd180"
        elif not self.audio_name:
            text, colour = self.audio_problem or "No speakers or headphones found – connect one and it will start automatically", "#ffd180"
        else:
            model = "accurate" if self.model_key == "accurate" else "fast"
            text, colour = f"●  Listening to {self.audio_name}  ·  {model} model  ·  right-click for options", FG_DIM
        self.status.configure(text=text, fg=colour)

    def write_transcript(self, when, text):
        if not self.settings["save_transcript"] or isinstance(self.source, FileSource):
            return
        try:
            if self.transcript is None:
                os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
                path = os.path.join(TRANSCRIPT_DIR, when.strftime("Subtitles %Y-%m-%d %H.%M.txt"))
                self.transcript = open(path, "a", encoding="utf-8")
                self.transcript.write(f"Live Subtitles transcript – {when:%A %d %B %Y, %H:%M}\n\n")
            self.transcript.write(f"[{when:%H:%M:%S}] {text}\n")
            self.transcript.flush()
        except Exception:
            log.exception("Could not write transcript")

    def _poll(self):
        changed = False
        try:
            while True:
                msg = self.ui_q.get_nowait()
                kind = msg[0]
                if kind == "partial":
                    self.partial = msg[1]
                    changed = True
                elif kind == "final":
                    self.finals = (self.finals + [msg[1]])[-40:]
                    self.partial = ""
                    changed = True
                    self.write_transcript(msg[2], msg[1])
                elif kind == "status":
                    self.status.configure(text=msg[1], fg=FG_DIM)
                elif kind == "ready":
                    self.model_key, self.error = msg[1], None
                elif kind == "model":
                    self.settings["model"] = msg[1]
                    self.model_var.set(msg[1])
                    save_settings(self.settings)
                elif kind == "audio":
                    self.audio_name = msg[1]
                    self.audio_problem = msg[2] if len(msg) > 2 else None
                elif kind == "error":
                    self.error = msg[1]
                elif kind == "notice":
                    self.notice, self.notice_until = msg[1], time.monotonic() + 8
        except queue.Empty:
            pass
        if changed and not self.transcriber.paused:
            self.render()
        self.update_status()
        self.root.after(50, self._poll)

    def quit(self):
        try:
            self._remember_geometry()
            self.transcriber.stop_event.set()
            self.source.stop()
            if self.transcript:
                self.transcript.close()
        finally:
            self.root.destroy()

    def run(self):
        self.root.mainloop()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def already_running():
    if IS_MAC:
        import fcntl
        global _lock_file                # stays open (and locked) until we exit
        _lock_file = open(os.path.join(DATA_DIR, "lock"), "w")
        try:
            fcntl.flock(_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        return False
    ctypes.windll.kernel32.CreateMutexW(None, False, "LiveSubtitles.SingleInstance")
    return ctypes.windll.kernel32.GetLastError() == 183   # ERROR_ALREADY_EXISTS


def run_headless(transcriber, source, ui_q):
    t0 = time.monotonic()
    while True:
        try:
            msg = ui_q.get(timeout=0.2)
        except queue.Empty:
            done = getattr(source, "finished", None)
            if done is not None and done.is_set() and transcriber.idle() and transcriber.model:
                time.sleep(1.5)
                if transcriber.idle() and ui_q.empty():
                    break
            continue
        stamp = f"{time.monotonic() - t0:6.1f}s"
        if msg[0] == "final":
            print(f"{stamp} FINAL   {msg[1]}", flush=True)
        elif msg[0] == "partial":
            print(f"{stamp} live    {msg[1]}", flush=True)
        else:
            print(f"{stamp} [{msg[0]}] {' '.join(str(a) for a in msg[1:])}", flush=True)
    transcriber.stop_event.set()


def main():
    parser = argparse.ArgumentParser(description="Live subtitles for whatever is playing on this PC")
    parser.add_argument("--test-audio", help="use a 16-bit WAV file instead of the speakers")
    parser.add_argument("--headless", action="store_true", help="no window; print to the console")
    parser.add_argument("--threads", type=int, help="CPU threads for speech recognition")
    parser.add_argument("--model", choices=sorted(MODELS), help="override the saved model")
    parser.add_argument("--list-devices", action="store_true", help="list capturable audio outputs")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    setup_logging(args.verbose)

    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)   # sharp text on scaled screens
        except Exception:
            pass

    settings = load_settings()
    if args.model:
        settings["model"] = args.model

    ui_q = queue.Queue()
    transcriber = Transcriber(settings, ui_q)
    transcriber.requested_model = settings["model"]
    if args.threads:
        transcriber.threads_override = args.threads
    on_status = lambda *msg: ui_q.put(msg)  # noqa: E731
    if args.test_audio:
        source = FileSource(args.test_audio, transcriber.feed, on_status)
    else:
        capture = MacCapture if IS_MAC else LoopbackCapture
        source = capture(transcriber.feed, on_status, settings["device"])

    if args.list_devices:
        print("\n".join(source.list_devices()) or "No output devices found")
        return

    if not args.headless and not args.test_audio and already_running():
        import tkinter.messagebox as mb
        mb.showinfo("Live Subtitles", "Live Subtitles is already running.")
        return

    log.info("Starting (model=%s, threads=%s)", settings["model"], transcriber.threads())
    transcriber.start()
    source.start()
    if args.headless:
        run_headless(transcriber, source, ui_q)
    else:
        SubtitleWindow(settings, transcriber, source, ui_q).run()
    source.stop()
    logging.shutdown()


if __name__ == "__main__":
    main()

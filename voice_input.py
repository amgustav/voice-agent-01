import gc
import io
import time
import threading
import numpy as np
import sounddevice as sd
from openai import OpenAI


SAMPLE_RATE = 16000
ENERGY_THRESHOLD = 0.008
FRAME_MS = 30
MIN_RECORD_DURATION = 3.0
MAX_RECORD_DURATION = 15.0
SILENCE_DURATION = 1.5
RECORD_TIMEOUT = 20.0

VALID_KEYWORDS = {"fråga", "fraga", "svara", "avsluta", "sluta", "quit", "skicka", "meddela"}

BASE_PROMPT_WORDS = "fråga, svara, avsluta, luncha, middag, fredag, lördag, måndag, tisdag, onsdag, torsdag, imorgon"

_consecutive_timeouts = 0
_consecutive_quiet = 0


def _get_input_device():
    """Query and select the input device explicitly, forcing a fresh connection."""
    devices = sd.query_devices()
    default_input = sd.default.device[0] if isinstance(sd.default.device, tuple) else sd.default.device
    if default_input is None or default_input < 0:
        for i, d in enumerate(devices):
            if d['max_input_channels'] > 0:
                default_input = i
                break
    return default_input


def _reset_audio_soft():
    """Reset the default input device between recordings."""
    sd.stop()
    sd.default.reset()
    sd.default.device = (_get_input_device(), sd.default.device[1] if isinstance(sd.default.device, tuple) else None)


def _reset_audio():
    """Full audio system reset after repeated failures."""
    global _consecutive_timeouts, _consecutive_quiet
    sd.stop()
    sd._terminate()
    sd._initialize()
    gc.collect()
    time.sleep(1.0)
    _consecutive_timeouts = 0
    _consecutive_quiet = 0
    print("Ljud återställt")


def _record_audio_inner(stop_event):
    """Record audio with energy-based silence detection."""
    frame_size = int(SAMPLE_RATE * FRAME_MS / 1000)
    max_frames = int(MAX_RECORD_DURATION * 1000 / FRAME_MS)
    min_frames = int(MIN_RECORD_DURATION * 1000 / FRAME_MS)
    silence_frames = int(SILENCE_DURATION * 1000 / FRAME_MS)

    frames = []
    silent_count = 0
    speech_detected = False

    device = _get_input_device()
    print("🎙 Speak now...")
    stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device)
    try:
        stream.start()
        for _ in range(max_frames):
            if stop_event.is_set():
                break
            data, _ = stream.read(frame_size)
            frames.append(data.copy())

            energy = np.abs(data).mean()

            if energy >= ENERGY_THRESHOLD:
                speech_detected = True
                silent_count = 0
            else:
                silent_count += 1

            if speech_detected and len(frames) >= min_frames and silent_count >= silence_frames:
                break
    finally:
        stream.stop()
        stream.close()
        _reset_audio_soft()

    if not frames:
        return None

    audio = np.concatenate(frames)
    duration = len(audio) / SAMPLE_RATE
    avg_energy = np.abs(audio).mean()
    print(f"Recording stopped. Duration: {duration:.1f}s, Energy: {avg_energy:.4f}")

    if avg_energy < ENERGY_THRESHOLD:
        print("Audio too quiet, skipping transcription.")
        return None

    return audio


def record_audio():
    """Record audio with timeout protection and microphone recovery."""
    global _consecutive_timeouts, _consecutive_quiet

    result = [None]
    error = [None]
    stop_event = threading.Event()

    def _run():
        try:
            result[0] = _record_audio_inner(stop_event)
        except Exception as e:
            error[0] = e

    print("Listening... (speak now, silence stops recording)")
    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join(timeout=RECORD_TIMEOUT)

    if thread.is_alive():
        print("Recording timed out.")
        stop_event.set()
        thread.join(timeout=2.0)
        _consecutive_timeouts += 1
        if _consecutive_timeouts >= 3:
            _reset_audio()
        time.sleep(0.5)
        return None

    if error[0]:
        print(f"Recording error: {error[0]}")
        _consecutive_timeouts += 1
        if _consecutive_timeouts >= 3:
            _reset_audio()
        time.sleep(0.5)
        return None

    _consecutive_timeouts = 0

    if result[0] is None:
        _consecutive_quiet += 1
        if _consecutive_quiet >= 2:
            _reset_audio()
        time.sleep(0.5)
        return None

    _consecutive_quiet = 0
    time.sleep(0.5)
    return result[0]


def is_valid_transcription(text):
    """Check if transcription looks like a real command vs Whisper gibberish."""
    cleaned = text.strip().lower().rstrip(".!?,")
    if len(cleaned) < 3:
        return False
    # Check for known valid keywords
    words = cleaned.split()
    for word in words:
        if word in VALID_KEYWORDS:
            return True
    # Reject common Whisper hallucinations on silence
    gibberish_markers = [
        "amara.org", "undertexter", "undertextning", "prenumerera",
        "gilla", "subscribe", "thank you for watching",
        "tack för att ni tittade", "musik", "♪",
    ]
    for marker in gibberish_markers:
        if marker in cleaned:
            return False
    # Accept if it has enough real Swedish words (at least 2 words)
    if len(words) >= 2:
        return True
    return False


def transcribe(audio, contacts=None):
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((audio * 32767).astype(np.int16).tobytes())
    buf.seek(0)
    buf.name = "audio.wav"

    prompt_parts = [BASE_PROMPT_WORDS]
    if contacts:
        contact_names = ", ".join(name.capitalize() for name in contacts)
        prompt_parts.append(contact_names)
    prompt = ", ".join(prompt_parts)

    client = OpenAI()
    result = client.audio.transcriptions.create(
        model="whisper-1",
        file=buf,
        language="sv",
        prompt=prompt,
    )
    text = result.text.strip()

    if not is_valid_transcription(text):
        print(f"Rejected transcription as noise: \"{text}\"")
        return None

    return text

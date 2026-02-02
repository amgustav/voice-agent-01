import io
import os
import time
import wave
import threading
import numpy as np
import requests
import sounddevice as sd
from openai import OpenAI


SAMPLE_RATE = 16000
ENERGY_THRESHOLD = 0.003
FRAME_MS = 30
MIN_RECORD_DURATION = 3.0
MAX_RECORD_DURATION = 15.0
SILENCE_DURATION = 1.5
RECORD_TIMEOUT = 20.0
TRANSCRIBE_TIMEOUT = 10.0
SPEAK_LOCK_PATH = "/tmp/voice_agent_speaking.lock"

VALID_KEYWORDS = {"fråga", "fraga", "svara", "avsluta", "sluta", "quit", "skicka", "meddela"}

_low_energy_count = 0
_timeout_count = 0


def _reset_audio(aggressive=False):
    """Full audio subsystem reset to prevent mic degradation."""
    sd.stop()
    sd.default.reset()
    if aggressive:
        print("Mikrofon problem - startar om...")
        time.sleep(2.0)
    else:
        time.sleep(0.5)


def _wait_for_speaker_lock():
    """Wait for speaker lock to be cleared before recording (max 10s)."""
    if not os.path.exists(SPEAK_LOCK_PATH):
        return
    print("Väntar på att talaren ska bli klar...")
    for _ in range(100):
        if not os.path.exists(SPEAK_LOCK_PATH):
            return
        time.sleep(0.1)
    try:
        os.remove(SPEAK_LOCK_PATH)
    except OSError:
        pass

BASE_PROMPT_WORDS = "fråga, svara, avsluta, luncha, middag, fredag, lördag, måndag, tisdag, onsdag, torsdag, imorgon"

DEEPGRAM_KEYTERMS = ["Gustav", "fråga", "svara", "avsluta", "luncha", "fredag", "måndag", "imorgon"]


def cleanup_audio():
    """Stop all audio streams and release the microphone."""
    try:
        sd.stop()
    except Exception:
        pass
    print("Mikrofon stängd.")


def _record_audio_inner(stop_event):
    """Record audio with energy-based silence detection."""
    global _low_energy_count

    # Re-query default input device to force fresh connection
    try:
        device_info = sd.query_devices(kind='input')
        print(f"Input device: {device_info['name']}")
    except Exception as e:
        print(f"Device query failed: {e}")

    frame_size = int(SAMPLE_RATE * FRAME_MS / 1000)
    max_frames = int(MAX_RECORD_DURATION * 1000 / FRAME_MS)
    min_frames = int(MIN_RECORD_DURATION * 1000 / FRAME_MS)
    silence_frames = int(SILENCE_DURATION * 1000 / FRAME_MS)

    frames = []
    silent_count = 0
    speech_detected = False

    speaker_interrupted = False
    stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32")
    try:
        stream.start()
        for _ in range(max_frames):
            if stop_event.is_set():
                break
            # If speaker lock appears mid-recording, stop and discard
            if os.path.exists(SPEAK_LOCK_PATH):
                print("Speaker lock detected during recording - discarding audio")
                speaker_interrupted = True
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

    if speaker_interrupted:
        return None

    if not frames:
        _low_energy_count += 1
        return None

    audio = np.concatenate(frames)
    duration = len(audio) / SAMPLE_RATE
    avg_energy = np.abs(audio).mean()
    print(f"Recording stopped. Duration: {duration:.1f}s, Energy: {avg_energy:.4f}")

    if avg_energy < ENERGY_THRESHOLD:
        print("Audio too quiet, skipping transcription.")
        return None

    _low_energy_count = 0

    return audio


def record_audio():
    """Record audio with timeout protection and aggressive mic reset."""
    global _low_energy_count, _timeout_count

    # Aggressive reset if 3 consecutive low-energy recordings
    if _low_energy_count >= 3:
        _reset_audio(aggressive=True)
        _low_energy_count = 0

    # Auto-restart after 2 consecutive timeouts
    if _timeout_count >= 2:
        print("Startar om mikrofon...")
        _reset_audio(aggressive=True)
        _timeout_count = 0

    # Wait for notification speaker to finish
    _wait_for_speaker_lock()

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

    timed_out = thread.is_alive()
    if timed_out:
        print("Recording timed out.")
        stop_event.set()
        thread.join(timeout=2.0)
        _timeout_count += 1
        print(f"Timeout streak: {_timeout_count}/2")
    else:
        _timeout_count = 0

    # Full audio reset after EVERY recording
    _reset_audio()

    if timed_out:
        return None

    if error[0]:
        print(f"Recording error: {error[0]}")
        return None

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
        "gilla", "subscribe", "thank you", "watching", "video",
        "like and share", "patreon",
        "tack för att ni tittade", "musik", "♪",
    ]
    for marker in gibberish_markers:
        if marker in cleaned:
            return False
    # Accept if it has enough real Swedish words (at least 2 words)
    if len(words) >= 2:
        return True
    return False


def _make_wav_bytes(audio):
    """Convert numpy audio array to WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((audio * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


def _transcribe_whisper(wav_bytes, prompt):
    """Transcribe using OpenAI Whisper."""
    buf = io.BytesIO(wav_bytes)
    buf.name = "audio.wav"
    client = OpenAI()
    result = client.audio.transcriptions.create(
        model="whisper-1",
        file=buf,
        language="sv",
        prompt="This is Swedish only. Transcribe in Swedish. " + prompt,
    )
    return result.text.strip()


def _transcribe_deepgram(wav_bytes):
    """Transcribe using Deepgram Nova-3."""
    api_key = os.environ.get("DEEPGRAM_API_KEY")
    if not api_key:
        return None
    resp = requests.post(
        "https://api.deepgram.com/v1/listen",
        params={
            "model": "nova-3",
            "language": "sv",
            "keyterm": DEEPGRAM_KEYTERMS,
        },
        headers={
            "Authorization": f"Token {api_key}",
            "Content-Type": "audio/wav",
        },
        data=wav_bytes,
        timeout=TRANSCRIBE_TIMEOUT,
    )
    resp.raise_for_status()
    transcript = resp.json()["results"]["channels"][0]["alternatives"][0]["transcript"]
    return transcript.strip()


def _has_contact(text, contacts):
    """Check if text contains a known contact name."""
    words = text.strip().lower().rstrip(".!?,").split()
    contact_names = {name.lower() for name in (contacts or {})}
    return any(word.rstrip(".!?,") in contact_names for word in words)


def _count_keywords(text):
    """Count valid command keywords in text."""
    words = text.strip().lower().rstrip(".!?,").split()
    return sum(1 for word in words if word.rstrip(".!?,") in VALID_KEYWORDS)


def _pick_best(whisper_text, deepgram_text, contacts):
    """Pick the best transcription using priority: contact names > keywords > Whisper default."""
    whisper_valid = whisper_text and is_valid_transcription(whisper_text)
    deepgram_valid = deepgram_text and is_valid_transcription(deepgram_text)

    if whisper_valid and deepgram_valid:
        w_contact = _has_contact(whisper_text, contacts)
        d_contact = _has_contact(deepgram_text, contacts)

        # Priority 1: prefer the one with a known contact name
        if w_contact and not d_contact:
            print(f"Chose Whisper (has contact name)")
            return whisper_text
        if d_contact and not w_contact:
            print(f"Chose Deepgram (has contact name)")
            return deepgram_text

        # Priority 2: more valid command words
        w_kw = _count_keywords(whisper_text)
        d_kw = _count_keywords(deepgram_text)
        if w_kw > d_kw:
            print(f"Chose Whisper (keywords {w_kw} vs {d_kw})")
            return whisper_text
        if d_kw > w_kw:
            print(f"Chose Deepgram (keywords {d_kw} vs {w_kw})")
            return deepgram_text

        # Priority 3: default to Whisper
        print(f"Chose Whisper (default tiebreak)")
        return whisper_text

    if whisper_valid:
        print("Chose Whisper (only valid)")
        return whisper_text
    if deepgram_valid:
        print("Chose Deepgram (only valid)")
        return deepgram_text

    # Neither valid — return the longer one, or None if both are gibberish
    if whisper_text and deepgram_text:
        pick = deepgram_text if len(deepgram_text) > len(whisper_text) else whisper_text
        print(f"Neither valid, returning longer: \"{pick}\"")
        return pick
    result = whisper_text or deepgram_text
    if result:
        print(f"Rejected transcription as noise: \"{result}\"")
    return None


def transcribe(audio, contacts=None):
    """Transcribe audio using both Whisper and Deepgram in parallel."""
    wav_bytes = _make_wav_bytes(audio)

    prompt_parts = [BASE_PROMPT_WORDS]
    if contacts:
        contact_names = ", ".join(name.capitalize() for name in contacts)
        prompt_parts.append(contact_names)
    prompt = ", ".join(prompt_parts)

    whisper_result = [None]
    deepgram_result = [None]

    def run_whisper():
        try:
            whisper_result[0] = _transcribe_whisper(wav_bytes, prompt)
        except Exception as e:
            print(f"Whisper error: {e}")

    def run_deepgram():
        try:
            deepgram_result[0] = _transcribe_deepgram(wav_bytes)
        except Exception:
            pass

    t1 = threading.Thread(target=run_whisper, daemon=True)
    t2 = threading.Thread(target=run_deepgram, daemon=True)
    t1.start()
    t2.start()
    t1.join(timeout=TRANSCRIBE_TIMEOUT)
    t2.join(timeout=TRANSCRIBE_TIMEOUT)

    w = whisper_result[0]
    d = deepgram_result[0]
    print(f"Whisper: \"{w}\"")
    print(f"Deepgram: \"{d}\"")

    return _pick_best(w, d, contacts)

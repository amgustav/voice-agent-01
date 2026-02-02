import io
import threading
import numpy as np
import sounddevice as sd
import webrtcvad
from openai import OpenAI


SAMPLE_RATE = 16000
MIN_AUDIO_ENERGY = 0.012
VAD_AGGRESSIVENESS = 2
VAD_FRAME_MS = 30
SILENCE_DURATION = 2.0
MIN_RECORD_DURATION = 4.0
MAX_RECORD_DURATION = 15.0
RECORD_TIMEOUT = 20.0

VALID_KEYWORDS = {"fråga", "fraga", "svara", "avsluta", "sluta", "quit", "skicka", "meddela"}

BASE_PROMPT_WORDS = "fråga, svara, avsluta, luncha, middag, fredag, lördag, måndag, tisdag, onsdag, torsdag, imorgon"


def _record_audio_inner(stop_event):
    """Record audio with VAD-based silence detection and max duration."""
    vad = webrtcvad.Vad(VAD_AGGRESSIVENESS)
    frame_size = int(SAMPLE_RATE * VAD_FRAME_MS / 1000)
    max_frames = int(MAX_RECORD_DURATION * 1000 / VAD_FRAME_MS)
    min_frames = int(MIN_RECORD_DURATION * 1000 / VAD_FRAME_MS)
    silence_frames = int(SILENCE_DURATION * 1000 / VAD_FRAME_MS)

    frames = []
    silent_count = 0

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32") as stream:
        print("🎙 Speak now...")
        for _ in range(max_frames):
            if stop_event.is_set():
                break
            data, _ = stream.read(frame_size)
            frames.append(data.copy())

            pcm = (data * 32767).astype(np.int16).tobytes()
            is_speech = vad.is_speech(pcm, SAMPLE_RATE)

            if not is_speech:
                silent_count += 1
            else:
                silent_count = 0

            if silent_count >= silence_frames and len(frames) >= min_frames:
                break

    if not frames:
        return None

    audio = np.concatenate(frames)
    duration = len(audio) / SAMPLE_RATE
    energy = np.abs(audio).mean()
    print(f"Recording stopped. Duration: {duration:.1f}s, Energy: {energy:.4f}")

    if energy < MIN_AUDIO_ENERGY:
        print("Audio too quiet, skipping transcription.")
        return None

    return audio


def record_audio():
    """Record audio with timeout protection."""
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

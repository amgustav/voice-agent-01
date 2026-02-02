import io
import numpy as np
import sounddevice as sd
from openai import OpenAI


SAMPLE_RATE = 16000
SILENCE_THRESHOLD = 0.04
SILENCE_DURATION = 2.0
MIN_AUDIO_ENERGY = 0.012

VALID_KEYWORDS = {"fråga", "fraga", "svara", "avsluta", "sluta", "quit", "skicka", "meddela"}


def record_audio():
    print("Listening... (speak now, silence stops recording)")
    frames = []
    silent_chunks = 0
    chunk_duration = 0.1
    chunk_size = int(SAMPLE_RATE * chunk_duration)
    max_silent = int(SILENCE_DURATION / chunk_duration)
    min_frames = int(4.0 / chunk_duration)

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32") as stream:
        print("🎙 Speak now...")
        while True:
            data, _ = stream.read(chunk_size)
            frames.append(data.copy())
            volume = np.abs(data).mean()
            if volume < SILENCE_THRESHOLD:
                silent_chunks += 1
            else:
                silent_chunks = 0
            if silent_chunks >= max_silent and len(frames) > min_frames:
                break

    audio = np.concatenate(frames)
    duration = len(audio) / SAMPLE_RATE
    energy = np.abs(audio).mean()
    print(f"Recording stopped. Duration: {duration:.1f}s, Energy: {energy:.4f}")

    if energy < MIN_AUDIO_ENERGY:
        print("Audio too quiet, skipping transcription.")
        return None

    return audio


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


def transcribe(audio):
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((audio * 32767).astype(np.int16).tobytes())
    buf.seek(0)
    buf.name = "audio.wav"

    client = OpenAI()
    result = client.audio.transcriptions.create(
        model="whisper-1",
        file=buf,
        language="sv",
        prompt="fråga, svara, avsluta, Gustav, luncha, middag, fredag, lördag, måndag, tisdag, onsdag, torsdag, imorgon",
    )
    text = result.text.strip()

    if not is_valid_transcription(text):
        print(f"Rejected transcription as noise: \"{text}\"")
        return None

    return text

import io
import numpy as np
import sounddevice as sd
from openai import OpenAI


SAMPLE_RATE = 16000
SILENCE_THRESHOLD = 0.02
SILENCE_DURATION = 2.0


def record_audio():
    print("Listening... (speak now, silence stops recording)")
    frames = []
    silent_chunks = 0
    chunk_duration = 0.1
    chunk_size = int(SAMPLE_RATE * chunk_duration)
    max_silent = int(SILENCE_DURATION / chunk_duration)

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
            if silent_chunks >= max_silent and len(frames) > max_silent:
                break

    audio = np.concatenate(frames)
    duration = len(audio) / SAMPLE_RATE
    print(f"Recording stopped. Duration: {duration:.1f}s")
    return audio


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
    )
    return result.text

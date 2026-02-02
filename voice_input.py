import os
import time
import threading

import numpy as np
import sounddevice as sd

from core.transcription import transcribe as _core_transcribe, SAMPLE_RATE

ENERGY_THRESHOLD = 0.003
FRAME_MS = 30
MIN_RECORD_DURATION = 3.0
MAX_RECORD_DURATION = 15.0
SILENCE_DURATION = 1.5
RECORD_TIMEOUT = 20.0
SPEAK_LOCK_PATH = "/tmp/voice_agent_speaking.lock"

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

    if _low_energy_count >= 3:
        _reset_audio(aggressive=True)
        _low_energy_count = 0

    if _timeout_count >= 2:
        print("Startar om mikrofon...")
        _reset_audio(aggressive=True)
        _timeout_count = 0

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

    _reset_audio()

    if timed_out:
        return None

    if error[0]:
        print(f"Recording error: {error[0]}")
        return None

    return result[0]


def transcribe(audio, contacts=None):
    """Transcribe audio using core transcription module."""
    return _core_transcribe(audio, contacts)

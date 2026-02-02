import io
import os
import wave
import threading

import numpy as np
import requests
from openai import OpenAI

SAMPLE_RATE = 16000
TRANSCRIBE_TIMEOUT = 10.0
VALID_KEYWORDS = {"fråga", "fraga", "svara", "avsluta", "sluta", "quit", "skicka", "meddela"}
BASE_PROMPT_WORDS = "fråga, svara, avsluta, luncha, middag, fredag, lördag, måndag, tisdag, onsdag, torsdag, imorgon"
DEEPGRAM_KEYTERMS = ["Gustav", "fråga", "svara", "avsluta", "luncha", "fredag", "måndag", "imorgon"]


def make_wav_bytes(audio):
    """Convert numpy audio array to WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((audio * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


def is_valid_transcription(text):
    """Check if transcription looks like a real command vs Whisper gibberish."""
    cleaned = text.strip().lower().rstrip(".!?,")
    if len(cleaned) < 3:
        return False
    words = cleaned.split()
    for word in words:
        if word in VALID_KEYWORDS:
            return True
    gibberish_markers = [
        "amara.org", "undertexter", "undertextning", "prenumerera",
        "gilla", "subscribe", "thank you", "watching", "video",
        "like and share", "patreon",
        "tack för att ni tittade", "musik", "\u266a",
    ]
    for marker in gibberish_markers:
        if marker in cleaned:
            return False
    if len(words) >= 2:
        return True
    return False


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
    """Pick best transcription: contact names > keywords > Whisper default."""
    whisper_valid = whisper_text and is_valid_transcription(whisper_text)
    deepgram_valid = deepgram_text and is_valid_transcription(deepgram_text)

    if whisper_valid and deepgram_valid:
        w_contact = _has_contact(whisper_text, contacts)
        d_contact = _has_contact(deepgram_text, contacts)
        if w_contact and not d_contact:
            return whisper_text
        if d_contact and not w_contact:
            return deepgram_text
        w_kw = _count_keywords(whisper_text)
        d_kw = _count_keywords(deepgram_text)
        if w_kw > d_kw:
            return whisper_text
        if d_kw > w_kw:
            return deepgram_text
        return whisper_text

    if whisper_valid:
        return whisper_text
    if deepgram_valid:
        return deepgram_text

    if whisper_text and deepgram_text:
        return deepgram_text if len(deepgram_text) > len(whisper_text) else whisper_text
    return whisper_text or deepgram_text or None


def _build_prompt(contacts):
    """Build transcription prompt with contact names."""
    prompt_parts = [BASE_PROMPT_WORDS]
    if contacts:
        contact_names = ", ".join(name.capitalize() for name in contacts)
        prompt_parts.append(contact_names)
    return ", ".join(prompt_parts)


def _run_parallel_transcription(wav_bytes, prompt):
    """Run Whisper and Deepgram transcription in parallel."""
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

    return whisper_result[0], deepgram_result[0]


def transcribe(audio, contacts=None):
    """Transcribe numpy audio array using Whisper + Deepgram in parallel."""
    wav_bytes = make_wav_bytes(audio)
    return transcribe_wav_bytes(wav_bytes, contacts)


def transcribe_wav_bytes(wav_bytes, contacts=None):
    """Transcribe WAV bytes using Whisper + Deepgram in parallel."""
    prompt = _build_prompt(contacts)
    w, d = _run_parallel_transcription(wav_bytes, prompt)
    print(f"Whisper: \"{w}\"")
    print(f"Deepgram: \"{d}\"")
    return _pick_best(w, d, contacts)

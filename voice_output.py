import os
import re
import time

from elevenlabs.client import ElevenLabs
from elevenlabs.play import play

MATHIAS_VOICE_ID = "ygiXC2Oa1BiHksD3WkJZ"


def expand_swedish_abbreviations(text):
    text = text.replace('t.ex.', 'till exempel')
    text = text.replace('osv.', 'och så vidare')
    text = re.sub(r'\bkl\.', 'klockan ', text)
    text = re.sub(r'\bkl ', 'klockan ', text)
    text = re.sub(r'\bca\.', 'cirka ', text)
    text = re.sub(r'\bca ', 'cirka ', text)
    text = re.sub(r'\bmkt\b', 'mycket', text)
    text = re.sub(r'\bngn\b', 'någon', text)
    text = re.sub(r'\bngt\b', 'något', text)
    return text


def speak(text):
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        print("Warning: ELEVENLABS_API_KEY not set, skipping voice output")
        return

    client = ElevenLabs(api_key=api_key)
    cleaned = expand_swedish_abbreviations(text.rstrip())
    if cleaned and cleaned[-1] not in '.!?':
        cleaned += '.'
    print(f"[speak] Speaking with voice_id: {MATHIAS_VOICE_ID}")
    audio = client.text_to_speech.convert(
        voice_id=MATHIAS_VOICE_ID,
        text=cleaned,
        model_id="eleven_multilingual_v2",
        voice_settings={
            "stability": 0.5,
            "similarity_boost": 0.75,
            "style": 0.3,
            "use_speaker_boost": True,
        },
    )
    play(audio)
    time.sleep(0.5)

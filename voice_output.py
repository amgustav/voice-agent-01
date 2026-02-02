import os
import time

from elevenlabs.client import ElevenLabs
from elevenlabs.play import play

MATHIAS_VOICE_ID = "ygiXC2Oa1BiHksD3WkJZ"


def speak(text):
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        print("Warning: ELEVENLABS_API_KEY not set, skipping voice output")
        return

    client = ElevenLabs(api_key=api_key)
    cleaned = text.rstrip()
    if cleaned and cleaned[-1] not in '.!?…':
        cleaned += '.'
    padded_text = cleaned + "..."
    audio = client.text_to_speech.convert(
        voice_id=MATHIAS_VOICE_ID,
        text=padded_text,
        model_id="eleven_multilingual_v2",
        voice_settings={
            "stability": 0.7,
            "similarity_boost": 0.5,
            "style": 0.0,
            "use_speaker_boost": True,
        },
    )
    play(audio)
    time.sleep(0.5)

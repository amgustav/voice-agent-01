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
    padded_text = text.rstrip() + "..."
    audio = client.text_to_speech.convert(
        voice_id=MATHIAS_VOICE_ID,
        text=padded_text,
        model_id="eleven_multilingual_v2",
    )
    play(audio)
    time.sleep(0.3)

import os

from elevenlabs.client import ElevenLabs
from elevenlabs.play import play

VOICES = {
    "adam": "pNInz6obpgDQGcFmaJgB",
    "rachel": "21m00Tcm4TlvDq8ikWAM",
    "julian": "nPczCjzI2devNBz1zQrb",
    "mathias": "ygiXC2Oa1BiHksD3WkJZ",
    "domi": "AZnzlk1XvdvUeBnXmlld",
    "bella": "EXAVITQu4vr4xnSDxMaL",
    "josh": "TxGEqnHWrfWFTfGW9XjX",
    "sam": "yoZ06aMxZJJ28mfd3POQ",
}

DEFAULT_VOICE = "mathias"


def speak(text, voice=None):
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        print("Warning: ELEVENLABS_API_KEY not set, skipping voice output")
        return

    if voice is None:
        voice = os.getenv("ELEVENLABS_VOICE", DEFAULT_VOICE)

    # If it looks like a voice ID (long alphanumeric), use directly
    if len(voice) > 10:
        voice_id = voice
    else:
        voice_id = VOICES.get(voice.lower(), VOICES[DEFAULT_VOICE])

    client = ElevenLabs(api_key=api_key)
    audio = client.text_to_speech.convert(
        voice_id=voice_id,
        text=text,
        model_id="eleven_multilingual_v2",
    )
    play(audio)

import os
import time

import requests
from dotenv import load_dotenv

from voice_output import speak
from core.replies import build_speech_text

load_dotenv()

SERVER_URL = "https://adaptable-endurance-production-4f7e.up.railway.app"
POLL_INTERVAL = 5
SPEAK_LOCK_PATH = "/tmp/voice_agent_speaking.lock"


def _speak_with_lock(text):
    """Speak with lock file to prevent mic bleed in voice_agent."""
    try:
        with open(SPEAK_LOCK_PATH, "w") as f:
            f.write("")
    except OSError:
        pass
    time.sleep(1.5)
    try:
        speak(text)
    finally:
        time.sleep(1.0)
        try:
            os.remove(SPEAK_LOCK_PATH)
        except OSError:
            pass


def poll():
    print(f"Listening for replies from {SERVER_URL} ...")
    while True:
        try:
            resp = requests.get(f"{SERVER_URL}/recent-replies", timeout=10)
            resp.raise_for_status()
            replies = resp.json()

            for reply in replies:
                text = build_speech_text(reply)
                print(f"Speaking: {text}")
                _speak_with_lock(text)

                requests.post(
                    f"{SERVER_URL}/mark-spoken",
                    json={"id": reply["id"]},
                    timeout=10,
                )
        except Exception as e:
            print(f"Error: {e}")

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    poll()

import time

import requests
from dotenv import load_dotenv

from voice_output import speak

load_dotenv()

SERVER_URL = "https://adaptable-endurance-production-4f7e.up.railway.app"
POLL_INTERVAL = 5


def build_speech_text(reply):
    name = reply.get("recipient", "Okänd")
    interpretation = reply.get("interpretation", "OTHER")
    context = reply.get("context", {})
    event = context.get("event", "")
    time_str = context.get("time", "")

    if interpretation == "YES":
        label = "ja"
    elif interpretation == "NO":
        label = "nej"
    elif interpretation == "RESCHEDULE":
        label = "vill byta tid"
    else:
        label = reply.get("message", "")

    text = f"{name} svarade {label}"
    if event:
        text += f" på {event}"
        if time_str:
            text += f" {time_str}"
    return text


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
                speak(text)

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

import sys
import os

import anthropic
import requests
from dotenv import load_dotenv
from twilio.rest import Client

from core.contacts import load_json
from core.intent import parse_intent
from core.messaging import generate_message, send_sms, save_context

load_dotenv()


def main():
    if len(sys.argv) < 2:
        print("Usage: python main.py \"dinner saturday 7pm with john dave mike\"")
        sys.exit(1)

    user_input = sys.argv[1]

    anthropic_key = os.getenv("ANTHROPIC_API_KEY")
    twilio_sid = os.getenv("TWILIO_ACCOUNT_SID")
    twilio_token = os.getenv("TWILIO_AUTH_TOKEN")
    twilio_number = os.getenv("TWILIO_PHONE_NUMBER")

    if not all([anthropic_key, twilio_sid, twilio_token, twilio_number]):
        print("Error: missing environment variables. Check your .env file.")
        sys.exit(1)

    railway_url = os.getenv("RAILWAY_URL")

    voice_profile = load_json("voice_profile.json")
    contacts = load_json("contacts.json")

    claude = anthropic.Anthropic(api_key=anthropic_key)

    print(f"Parsing: \"{user_input}\"")
    intent = parse_intent(claude, user_input)
    print(f"Intent: event={intent['event']}, time={intent.get('time')}, recipients={intent['recipients']}")

    missing = [r for r in intent["recipients"] if r not in contacts]
    if missing:
        print(f"Error: unknown contacts: {', '.join(missing)}")
        sys.exit(1)

    message = generate_message(claude, voice_profile, intent)
    print(f"Message: \"{message}\"")

    twilio = Client(twilio_sid, twilio_token)

    for recipient in intent["recipients"]:
        phone = contacts[recipient]
        try:
            sid = send_sms(twilio, twilio_number, phone, message)
            save_context(
                recipient,
                message,
                message_type="invite",
                event=intent["event"],
                time=intent.get("time"),
            )
            if railway_url:
                try:
                    sync_url = f"{railway_url}/save-context"
                    sync_payload = {
                        "recipient": recipient,
                        "message": message,
                        "message_type": "invite",
                        "event": intent["event"],
                        "time": intent.get("time"),
                    }
                    print(f"Syncing context to Railway: POST {sync_url}")
                    resp = requests.post(sync_url, json=sync_payload, timeout=5)
                    print(f"Railway response: {resp.status_code} {resp.text}")
                except requests.RequestException as e:
                    print(f"Warning: failed to sync context to Railway: {e}")
            else:
                print("Warning: RAILWAY_URL not set, skipping remote context sync")
            print(f"Sent to {recipient} ({phone}) — SID: {sid}")
        except Exception as e:
            print(f"Failed to send to {recipient} ({phone}): {e}")

    print("Done.")


if __name__ == "__main__":
    main()

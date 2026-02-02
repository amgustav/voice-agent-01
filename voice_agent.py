import os
import argparse
import anthropic
import requests
from datetime import datetime
from dotenv import load_dotenv
from twilio.rest import Client

from voice_input import record_audio, transcribe
from voice_output import speak
from main import load_json, parse_intent, generate_message, send_sms

load_dotenv()

EXIT_WORDS = {"avsluta", "sluta", "quit"}


def process_command(claude, twilio, twilio_number, voice_profile, contacts, text):
    intent = parse_intent(claude, text)
    print(f"Intent: event={intent['event']}, time={intent.get('time')}, recipients={intent['recipients']}")

    missing = [r for r in intent["recipients"] if r not in contacts]
    if missing:
        print(f"Error: unknown contacts: {', '.join(missing)}")
        return

    message = generate_message(claude, voice_profile, intent)
    print(f"Message: \"{message}\"")

    sent = []
    for recipient in intent["recipients"]:
        phone = contacts[recipient]
        try:
            sid = send_sms(twilio, twilio_number, phone, message)
            print(f"Sent to {recipient} ({phone}) — SID: {sid}")
            sent.append(recipient)
        except Exception as e:
            print(f"Failed to send to {recipient} ({phone}): {e}")

    for recipient in sent:
        phone = contacts[recipient]
        try:
            resp = requests.post(
                "https://adaptable-endurance-production-4f7e.up.railway.app/save-context",
                json={
                    "recipient": recipient,
                    "phone": phone,
                    "message": message,
                    "event": intent.get("event"),
                    "time": intent.get("time"),
                    "timestamp": datetime.now().isoformat(),
                },
            )
            resp.raise_for_status()
            print(f"Context synced to server for {recipient}")
        except Exception as e:
            print(f"Context sync failed for {recipient}: {e}")

    if sent:
        names = ", ".join(sent)
        speak(f"Meddelande skickat till {names}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--continuous", action="store_true", help="Continuous listening mode")
    args = parser.parse_args()

    anthropic_key = os.getenv("ANTHROPIC_API_KEY")
    twilio_sid = os.getenv("TWILIO_ACCOUNT_SID")
    twilio_token = os.getenv("TWILIO_AUTH_TOKEN")
    twilio_number = os.getenv("TWILIO_PHONE_NUMBER")

    if not all([anthropic_key, twilio_sid, twilio_token, twilio_number]):
        print("Error: missing environment variables. Check your .env file.")
        return

    voice_profile = load_json("voice_profile.json")
    contacts = load_json("contacts.json")
    claude = anthropic.Anthropic(api_key=anthropic_key)
    twilio_client = Client(twilio_sid, twilio_token)

    if args.continuous:
        try:
            while True:
                print("\nLyssnar...")
                audio = record_audio()
                text = transcribe(audio)
                print(f"You said: \"{text}\"")

                if text.strip().lower().rstrip(".!?") in EXIT_WORDS:
                    print("Avslutar.")
                    break

                print("Bearbetar...")
                process_command(claude, twilio_client, twilio_number, voice_profile, contacts, text)
                print("Done.")
        except KeyboardInterrupt:
            print("\nAvslutar.")
    else:
        audio = record_audio()
        text = transcribe(audio)
        print(f"You said: \"{text}\"")

        process_command(claude, twilio_client, twilio_number, voice_profile, contacts, text)
        print("Done.")


if __name__ == "__main__":
    main()

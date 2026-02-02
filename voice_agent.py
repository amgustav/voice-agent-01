import os
import anthropic
from dotenv import load_dotenv
from twilio.rest import Client

from voice_input import record_audio, transcribe
from voice_output import speak
from main import load_json, parse_intent, generate_message, send_sms

load_dotenv()


def main():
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
    twilio = Client(twilio_sid, twilio_token)

    audio = record_audio()
    text = transcribe(audio)
    print(f"You said: \"{text}\"")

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

    if sent:
        names = ", ".join(sent)
        speak(f"Meddelande skickat till {names}")

    print("Done.")


if __name__ == "__main__":
    main()

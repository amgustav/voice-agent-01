import sys
import os

import anthropic
import requests
from dotenv import load_dotenv
from twilio.rest import Client

from core.contacts import load_json, fuzzy_match_contact, ensure_contacts_file
from core.intent import parse_intent
from core.messaging import generate_message, generate_reply, send_sms, save_context

load_dotenv()


def main():
    if len(sys.argv) < 2:
        print("Usage: python main.py \"fråga gustav om lunch på fredag\"")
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
    ensure_contacts_file()
    contacts = load_json("contacts.json")

    claude = anthropic.Anthropic(api_key=anthropic_key)

    print(f"Parsing: \"{user_input}\"")
    intent = parse_intent(user_input, list(contacts.keys()))
    intent_type = intent.get("intent_type", "UNKNOWN")
    print(f"Intent: type={intent_type}, event={intent.get('event')}, time={intent.get('time')}, recipient={intent.get('recipient')}")

    if intent_type == "REPLY":
        name = intent.get("recipient")
        message = intent.get("message", "")
        if not name or not message:
            print("Error: could not parse reply intent")
            sys.exit(1)

        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            print(f"Error: no contact named '{name}'. Add with: \"Add contact {name} +1234567890\"")
            sys.exit(1)

        phone = contacts[matched]
        reply_text = generate_reply(claude, voice_profile, message)
        print(f"Reply to {matched}: \"{reply_text}\"")

        twilio = Client(twilio_sid, twilio_token)
        try:
            sid = send_sms(twilio, twilio_number, phone, reply_text)
            save_context(matched, reply_text, message_type="reply")
            if railway_url:
                try:
                    resp = requests.post(
                        f"{railway_url}/save-context",
                        json={
                            "recipient": matched,
                            "message": reply_text,
                            "message_type": "reply",
                        },
                        timeout=5,
                    )
                    print(f"Railway response: {resp.status_code}")
                except requests.RequestException as e:
                    print(f"Warning: failed to sync context: {e}")
            print(f"Sent reply to {matched} ({phone}) — SID: {sid}")
        except Exception as e:
            print(f"Failed to send to {matched} ({phone}): {e}")

    elif intent_type == "INVITE":
        name = intent.get("recipient")
        if not name:
            print("Error: no recipient in intent")
            sys.exit(1)

        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            print(f"Error: no contact named '{name}'. Add with: \"Add contact {name} +1234567890\"")
            sys.exit(1)

        message = generate_message(claude, voice_profile, intent)
        print(f"Message: \"{message}\"")

        twilio = Client(twilio_sid, twilio_token)
        phone = contacts[matched]
        try:
            sid = send_sms(twilio, twilio_number, phone, message)
            save_context(
                matched,
                message,
                message_type="invite",
                event=intent.get("event"),
                time=intent.get("time"),
            )
            if railway_url:
                try:
                    resp = requests.post(
                        f"{railway_url}/save-context",
                        json={
                            "recipient": matched,
                            "message": message,
                            "message_type": "invite",
                            "event": intent.get("event"),
                            "time": intent.get("time"),
                        },
                        timeout=5,
                    )
                    print(f"Railway response: {resp.status_code}")
                except requests.RequestException as e:
                    print(f"Warning: failed to sync context: {e}")
            print(f"Sent to {matched} ({phone}) — SID: {sid}")
        except Exception as e:
            print(f"Failed to send to {matched} ({phone}): {e}")

    else:
        print(f"Unexpected intent type: {intent_type}")
        sys.exit(1)

    print("Done.")


if __name__ == "__main__":
    main()

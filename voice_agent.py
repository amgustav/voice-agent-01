import os
import signal
import sys
import argparse

import anthropic
import requests
from datetime import datetime
from dotenv import load_dotenv
from twilio.rest import Client

from voice_input import record_audio, transcribe, cleanup_audio
from voice_output import speak
from core.contacts import load_json, fuzzy_match_contact, resolve_recipients
from core.intent import parse_intent, parse_reply_command, is_actionable, is_exit_command
from core.messaging import generate_message, generate_reply, send_sms

load_dotenv()

RAILWAY_URL = "https://adaptable-endurance-production-4f7e.up.railway.app"


def process_reply(claude, twilio, twilio_number, voice_profile, contacts, name, message):
    """Handle 'svara [name] [message]' command."""
    matched = fuzzy_match_contact(name, contacts)
    if not matched:
        print(f"Error: unknown contact: {name}")
        speak(f"Känner inte till {name}")
        return

    name = matched
    phone = contacts[name]
    reply_text = generate_reply(claude, voice_profile, message)
    print(f"Reply to {name}: \"{reply_text}\"")

    try:
        sid = send_sms(twilio, twilio_number, phone, reply_text)
        print(f"Sent reply to {name} ({phone}) — SID: {sid}")
        try:
            requests.post(
                f"{RAILWAY_URL}/save-context",
                json={
                    "recipient": name,
                    "phone": phone,
                    "message": reply_text,
                    "message_type": "reply",
                    "timestamp": datetime.now().isoformat(),
                },
            )
            print(f"Context synced to server for {name}")
        except Exception as e:
            print(f"Context sync failed for {name}: {e}")
        speak(f"Svar skickat till {name}")
    except Exception as e:
        print(f"Failed to send reply to {name} ({phone}): {e}")
        speak(f"Kunde inte skicka till {name}")


def process_command(claude, twilio, twilio_number, voice_profile, contacts, text):
    intent = parse_intent(claude, text)
    print(f"Intent: event={intent['event']}, time={intent.get('time')}, recipients={intent['recipients']}")

    resolved, unresolved = resolve_recipients(intent["recipients"], contacts)
    if unresolved:
        print(f"Error: unknown contacts: {', '.join(unresolved)}")
        return

    intent["recipients"] = [resolved[r] for r in intent["recipients"]]
    print(f"Resolved recipients: {intent['recipients']}")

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
                f"{RAILWAY_URL}/save-context",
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

    def signal_handler(sig, frame):
        cleanup_audio()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)

    if args.continuous:
        try:
            while True:
                print("\nLyssnar...")
                try:
                    audio = record_audio()
                except Exception as e:
                    print(f"Recording error: {e}")
                    continue
                if audio is None:
                    print("Ingen röst upptäckt, lyssnar igen...")
                    continue

                text = transcribe(audio, contacts)
                if text is None:
                    speak("Förstod inte, säg igen")
                    continue

                print(f"You said: \"{text}\"")

                if is_exit_command(text):
                    print("Avslutar.")
                    break

                if not is_actionable(text, contacts):
                    print(f"No valid command or contact found in: \"{text}\"")
                    speak("Förstod inte, försök igen")
                    continue

                print("Bearbetar...")
                reply_parsed = parse_reply_command(text)
                if reply_parsed:
                    name, message = reply_parsed
                    if not message.strip():
                        speak("Förstod inte, försök igen")
                        continue
                    process_reply(claude, twilio_client, twilio_number, voice_profile, contacts, name, message)
                else:
                    process_command(claude, twilio_client, twilio_number, voice_profile, contacts, text)
                print("Done.")
        finally:
            cleanup_audio()
    else:
        try:
            audio = record_audio()
        except Exception as e:
            print(f"Recording error: {e}")
            return
        if audio is None:
            print("Ingen röst upptäckt.")
            return

        text = transcribe(audio, contacts)
        if text is None:
            print("Kunde inte tolka inspelningen.")
            return

        print(f"You said: \"{text}\"")

        if not is_actionable(text, contacts):
            print(f"No valid command or contact found in: \"{text}\"")
            return

        reply_parsed = parse_reply_command(text)
        if reply_parsed:
            name, message = reply_parsed
            if not message.strip():
                print("Tomt meddelande, avbryter.")
                return
            process_reply(claude, twilio_client, twilio_number, voice_profile, contacts, name, message)
        else:
            process_command(claude, twilio_client, twilio_number, voice_profile, contacts, text)
        print("Done.")


if __name__ == "__main__":
    main()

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
from core.contacts import (
    load_json, fuzzy_match_contact, ensure_contacts_file,
    add_contact, remove_contact, list_contact_names,
)
from core.intent import parse_intent, is_actionable, is_exit_command
from core.messaging import generate_message, generate_reply, send_sms

load_dotenv()

RAILWAY_URL = "https://adaptable-endurance-production-4f7e.up.railway.app"


def process_reply(claude, twilio, twilio_number, voice_profile, contacts, name, message):
    """Handle reply command: send exact message to contact."""
    matched = fuzzy_match_contact(name, contacts)
    if not matched:
        print(f"Error: unknown contact: {name}")
        speak(f"I don't have a number for {name}. Say add contact {name} followed by the phone number.")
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
        speak(f"Reply sent to {name}")
    except Exception as e:
        print(f"Failed to send reply to {name} ({phone}): {e}")
        speak(f"Could not send to {name}")


def process_invite(claude, twilio, twilio_number, voice_profile, contacts, intent):
    """Handle invite command: generate and send casual English invite."""
    name = intent.get("recipient")
    if not name:
        print("Error: no recipient in intent")
        speak("Didn't catch who you mean")
        return

    matched = fuzzy_match_contact(name, contacts)
    if not matched:
        print(f"Error: unknown contact: {name}")
        speak(f"I don't have a number for {name}. Say add contact {name} followed by the phone number.")
        return

    name = matched
    phone = contacts[name]
    event = intent.get("event", "")
    time_str = intent.get("time")
    print(f"Intent: event={event}, time={time_str}, recipient={name}")

    message = generate_message(claude, voice_profile, {"event": event, "time": time_str})
    print(f"Message: \"{message}\"")

    try:
        sid = send_sms(twilio, twilio_number, phone, message)
        print(f"Sent to {name} ({phone}) — SID: {sid}")
        try:
            requests.post(
                f"{RAILWAY_URL}/save-context",
                json={
                    "recipient": name,
                    "phone": phone,
                    "message": message,
                    "event": event,
                    "time": time_str,
                    "timestamp": datetime.now().isoformat(),
                },
            )
            print(f"Context synced to server for {name}")
        except Exception as e:
            print(f"Context sync failed for {name}: {e}")
        speak(f"Sent to {name}: {message}")
    except Exception as e:
        print(f"Failed to send to {name} ({phone}): {e}")
        speak(f"Could not send to {name}")


def process_add_contact(contacts, intent):
    """Handle add contact command."""
    name = intent.get("contact_name")
    phone = intent.get("phone_number")
    if not name or not phone:
        speak("I need a name and phone number. Say add contact followed by name and number.")
        return
    updated = add_contact(name, phone)
    contacts.clear()
    contacts.update(updated)
    speak(f"Got it, {name} added")


def process_list_contacts(contacts):
    """Handle list contacts command."""
    names = list_contact_names(contacts)
    if not names:
        speak("You have no contacts saved.")
        return
    count = len(names)
    names_str = " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]
    speak(f"You have {count} contact{'s' if count != 1 else ''}: {names_str}")


def process_remove_contact(contacts, intent):
    """Handle remove contact command."""
    name = intent.get("contact_name")
    if not name:
        speak("I need a name. Say remove followed by the contact name.")
        return
    matched, updated = remove_contact(name)
    if matched:
        contacts.clear()
        contacts.update(updated)
        speak(f"{matched.capitalize()} removed")
    else:
        speak(f"I don't have a contact named {name}")


def handle_intent(claude, twilio, twilio_number, voice_profile, contacts, text):
    """Parse intent with Claude and route to appropriate handler."""
    intent = parse_intent(text, list(contacts.keys()))
    intent_type = intent.get("intent_type", "UNKNOWN")
    print(f"Intent type: {intent_type}, confidence: {intent.get('confidence')}")

    if intent_type == "EXIT":
        return "EXIT"
    elif intent_type == "ADD_CONTACT":
        process_add_contact(contacts, intent)
    elif intent_type == "LIST_CONTACTS":
        process_list_contacts(contacts)
    elif intent_type == "REMOVE_CONTACT":
        process_remove_contact(contacts, intent)
    elif intent_type == "REPLY":
        name = intent.get("recipient")
        message = intent.get("message")
        if not name or not message:
            speak("Didn't catch that, try again")
            return None
        process_reply(claude, twilio, twilio_number, voice_profile, contacts, name, message)
    elif intent_type == "INVITE":
        process_invite(claude, twilio, twilio_number, voice_profile, contacts, intent)
    elif intent_type == "CHECK_STATUS":
        name = intent.get("recipient", "")
        speak(f"Checking if {name} has replied")
    else:
        speak("Didn't catch that, try again")

    return intent_type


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
    ensure_contacts_file()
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
                print("\nListening...")
                try:
                    audio = record_audio()
                except Exception as e:
                    print(f"Recording error: {e}")
                    continue
                if audio is None:
                    print("No speech detected, listening again...")
                    continue

                text = transcribe(audio, contacts)
                if text is None:
                    speak("Didn't catch that, say again")
                    continue

                print(f"You said: \"{text}\"")

                if is_exit_command(text):
                    print("Exiting.")
                    break

                if not is_actionable(text, contacts):
                    print(f"No valid command or contact found in: \"{text}\"")
                    speak("Didn't catch that, try again")
                    continue

                print("Processing...")
                result = handle_intent(claude, twilio_client, twilio_number, voice_profile, contacts, text)
                if result == "EXIT":
                    print("Exiting.")
                    break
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
            print("No speech detected.")
            return

        text = transcribe(audio, contacts)
        if text is None:
            print("Could not transcribe recording.")
            return

        print(f"You said: \"{text}\"")

        if not is_actionable(text, contacts):
            print(f"No valid command or contact found in: \"{text}\"")
            return

        result = handle_intent(claude, twilio_client, twilio_number, voice_profile, contacts, text)
        print("Done.")


if __name__ == "__main__":
    main()

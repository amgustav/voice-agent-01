import sys
import json
import os

import anthropic
import requests
from dotenv import load_dotenv
from twilio.rest import Client

from context import save_context

load_dotenv()

MODEL = "claude-sonnet-4-5-20250929"


def load_json(path):
    with open(path) as f:
        return json.load(f)


def strip_markdown_codeblock(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def parse_intent(client, user_input):
    response = client.messages.create(
        model=MODEL,
        max_tokens=256,
        system=(
            "You extract structured intent from casual text messages.\n"
            "Respond with ONLY a single valid JSON object. "
            "No explanation, no markdown, no code blocks, no extra text.\n"
            "Schema: {\"event\": string, \"time\": string, \"recipients\": [string]}\n"
            "Recipient names should be lowercase. "
            "If no time is mentioned, set time to null. "
            "If no event is clear, use the full input as the event."
        ),
        messages=[{"role": "user", "content": user_input}],
    )
    raw = strip_markdown_codeblock(response.content[0].text)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"Error: failed to parse Claude response as JSON: {e}")
        print(f"Raw response: {raw}")
        sys.exit(1)


def generate_message(client, voice_profile, intent):
    response = client.messages.create(
        model=MODEL,
        max_tokens=256,
        system=(
            "You write SMS messages in Swedish matching a casual Swedish texting style. "
            "Write like a 21-year-old Swedish guy texting his friends. "
            "ALWAYS respond in Swedish. Follow these rules EXACTLY:\n"
            f"Rules: {json.dumps(voice_profile['rules'])}\n"
            f"Slang to use naturally: {json.dumps(voice_profile['slang'])}\n"
            f"Example messages for tone reference: {json.dumps(voice_profile['examples'])}\n"
            f"BANNED WORDS (never use these): {json.dumps(voice_profile.get('banned_words', []))}\n"
            f"Always start with this greeting: {voice_profile.get('greeting', '')}\n"
            f"Use these phrase patterns: {json.dumps(voice_profile.get('phrase_patterns', {}))}\n\n"
            "Return ONLY the message text in Swedish. No quotes, no explanation."
        ),
        messages=[
            {
                "role": "user",
                "content": (
                    f"Write a text message about: {intent['event']}"
                    + (f" at {intent['time']}" if intent.get("time") else "")
                    + ". Keep it short and casual."
                ),
            }
        ],
    )
    return strip_markdown_codeblock(response.content[0].text)


def send_sms(twilio_client, from_number, to_number, body):
    message = twilio_client.messages.create(
        body=body,
        from_=from_number,
        to=to_number,
    )
    return message.sid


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
                    print(f"Payload: {json.dumps(sync_payload)}")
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

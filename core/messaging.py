import json
import os
import re
from datetime import datetime, timedelta

from core.intent import MODEL, strip_markdown_codeblock

CONTEXT_FILE = "context.json"


def fix_time_format(text):
    """Convert dot-separated times (11.30) to colon format (11:30)."""
    return re.sub(r'\b(\d{1,2})\.(\d{2})\b', r'\1:\2', text)


def generate_message(client, voice_profile, intent):
    """Generate an SMS invitation message in the user's texting style."""
    response = client.messages.create(
        model=MODEL,
        max_tokens=256,
        system=(
            "You write SMS messages in English matching a casual texting style. "
            "Write like a 21-year-old guy texting his friends. "
            "ALWAYS respond in English. Follow these rules EXACTLY:\n"
            f"Rules: {json.dumps(voice_profile['rules'])}\n"
            f"Slang to use naturally: {json.dumps(voice_profile['slang'])}\n"
            f"Example messages for tone reference: {json.dumps(voice_profile['examples'])}\n"
            f"BANNED WORDS (never use these): {json.dumps(voice_profile.get('banned_words', []))}\n"
            f"Always start with this greeting: {voice_profile.get('greeting', '')}\n"
            f"Use these phrase patterns: {json.dumps(voice_profile.get('phrase_patterns', {}))}\n\n"
            "TIME FORMATTING: Always use colon for times (11:30, 7:00, 3:15). "
            "NEVER use dots for time (not 11.30). Keep numeric time formats exactly as given. "
            "Never spell out clock times as words.\n\n"
            "ENERGY MATCHING: Match the energy of a real texting conversation. "
            "If the context is exciting or fun, use exclamation marks and enthusiasm (e.g. 'see you!' not 'See you.'). "
            "Mirror how real friends text — lowercase is fine, use ! for excitement, keep it natural. "
            "Don't over-capitalize or end with stiff periods when the vibe is casual and upbeat.\n\n"
            "Return ONLY the message text in English. No quotes, no explanation."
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
    return fix_time_format(strip_markdown_codeblock(response.content[0].text))


def generate_reply(client, voice_profile, message_intent):
    """Pass through the user's message directly. No rewriting, no LLM."""
    return fix_time_format(message_intent.strip())


def send_sms(twilio_client, from_number, to_number, body):
    """Send an SMS via Twilio. Returns the message SID."""
    print(f"[send_sms] Sending FROM: {from_number} TO: {to_number}")
    print(f"[send_sms] Body: {body[:50]}...")
    try:
        message = twilio_client.messages.create(
            body=body,
            from_=from_number,
            to=to_number,
        )
        print(f"[send_sms] Success! SID: {message.sid}")
        return message.sid
    except Exception as e:
        print(f"[send_sms] ERROR: {e}")
        raise


# --- Context persistence ---

def _load_context():
    if not os.path.exists(CONTEXT_FILE):
        return {}
    with open(CONTEXT_FILE) as f:
        return json.load(f)


def _save_context_file(data):
    with open(CONTEXT_FILE, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def save_context(recipient, message, message_type="invite", event=None, time=None, user_phone=None, recipient_phone=None):
    """Save message context for reply interpretation."""
    data = _load_context()
    # Key by recipient_phone if available, otherwise by recipient name
    key = recipient_phone if recipient_phone else recipient
    data[key] = {
        "recipient_name": recipient,
        "recipient_phone": recipient_phone,
        "user_phone": user_phone,  # The Seio user who sent this message
        "last_message": message,
        "message_type": message_type,
        "event": event,
        "time": time,
        "sent_at": datetime.now().isoformat(),
    }
    _save_context_file(data)


def get_recent_context(recipient, max_age_hours=72):
    """Get recent context for a recipient (within max_age_hours).

    recipient can be either a name or a phone number.
    """
    data = _load_context()
    # Try direct lookup first (by phone or name)
    entry = data.get(recipient)
    if not entry:
        # Also try searching by recipient_phone in case recipient is a phone
        for key, val in data.items():
            if val.get("recipient_phone") == recipient:
                entry = val
                break
    if not entry:
        return None
    sent_at = datetime.fromisoformat(entry["sent_at"])
    if datetime.now() - sent_at > timedelta(hours=max_age_hours):
        return None
    return entry


def clear_old_context(max_age_hours=72):
    """Remove context entries older than max_age_hours."""
    data = _load_context()
    now = datetime.now()
    cleaned = {}
    for recipient, entry in data.items():
        sent_at = datetime.fromisoformat(entry["sent_at"])
        if now - sent_at <= timedelta(hours=max_age_hours):
            cleaned[recipient] = entry
    _save_context_file(cleaned)

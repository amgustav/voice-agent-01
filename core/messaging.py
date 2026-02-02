import json
import os
from datetime import datetime, timedelta

from core.intent import MODEL, strip_markdown_codeblock

CONTEXT_FILE = "context.json"


def generate_message(client, voice_profile, intent):
    """Generate an SMS invitation message in the user's texting style."""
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


def generate_reply(client, voice_profile, message_intent):
    """Generate a follow-up reply in the user's texting style."""
    response = client.messages.create(
        model=MODEL,
        max_tokens=256,
        system=(
            "You write SMS follow-up replies in Swedish matching a casual Swedish texting style. "
            "Write like a 21-year-old Swedish guy replying to a friend in a conversation. "
            "This is NOT a first message - it's a reply in an ongoing conversation. "
            "Do NOT start with a greeting like 'tja'. Just reply naturally.\n"
            "ALWAYS respond in Swedish. Follow these rules EXACTLY:\n"
            f"Rules: {json.dumps(voice_profile['rules'])}\n"
            f"Slang to use naturally: {json.dumps(voice_profile['slang'])}\n"
            f"Follow-up reply examples for tone reference: {json.dumps(voice_profile.get('follow_up_examples', []))}\n"
            f"BANNED WORDS (never use these): {json.dumps(voice_profile.get('banned_words', []))}\n\n"
            "CRITICAL: If the user is providing a direct answer to a question (like a place, time, or name), "
            "just send that answer with minimal styling. Do NOT add agreement words like 'aa', 'visst', 'absolut', "
            "'funkar', 'låter bra', 'sure', 'okej' etc. Those are what the OTHER person would say, not the user.\n"
            "Example: if answering 'where?' with 'sthlm brewing', just send 'sthlm brewing' — NOT 'aa sthlm brewing funkar'.\n"
            "Return ONLY the message text in Swedish. No quotes, no explanation."
        ),
        messages=[
            {
                "role": "user",
                "content": (
                    f"The user wants to reply with this content: {message_intent}\n"
                    "Send it as-is with casual styling (lowercase, no punctuation). "
                    "Do NOT add agreement phrases or change the meaning."
                ),
            }
        ],
    )
    return strip_markdown_codeblock(response.content[0].text)


def send_sms(twilio_client, from_number, to_number, body):
    """Send an SMS via Twilio. Returns the message SID."""
    message = twilio_client.messages.create(
        body=body,
        from_=from_number,
        to=to_number,
    )
    return message.sid


# --- Context persistence ---

def _load_context():
    if not os.path.exists(CONTEXT_FILE):
        return {}
    with open(CONTEXT_FILE) as f:
        return json.load(f)


def _save_context_file(data):
    with open(CONTEXT_FILE, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def save_context(recipient, message, message_type="invite", event=None, time=None):
    """Save message context for reply interpretation."""
    data = _load_context()
    data[recipient] = {
        "last_message": message,
        "message_type": message_type,
        "event": event,
        "time": time,
        "sent_at": datetime.now().isoformat(),
    }
    _save_context_file(data)


def get_recent_context(recipient, max_age_hours=72):
    """Get recent context for a recipient (within max_age_hours)."""
    data = _load_context()
    entry = data.get(recipient)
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

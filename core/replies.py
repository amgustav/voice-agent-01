import json
import os
import re
import threading
import time

from core.intent import MODEL, strip_markdown_codeblock

REPLIES_FILE = "replies.json"
_replies_lock = threading.Lock()


def load_replies():
    """Load all replies from file."""
    if os.path.exists(REPLIES_FILE):
        with open(REPLIES_FILE) as f:
            return json.load(f)
    return []


def save_replies(replies):
    """Save replies to file."""
    with open(REPLIES_FILE, "w") as f:
        json.dump(replies, f, indent=2)


def store_reply(recipient, message, interpretation, context, detail=None, user_phone=None):
    """Store an interpreted reply (thread-safe).

    user_phone: The Seio user who should see this reply.
    """
    print(f"[store_reply] Storing message from '{recipient}' FOR user '{user_phone}'")
    print(f"[store_reply] Message: {message[:50]}..." if len(message) > 50 else f"[store_reply] Message: {message}")
    with _replies_lock:
        replies = load_replies()
        replies.append({
            "id": len(replies),
            "recipient": recipient,
            "message": message,
            "interpretation": interpretation,
            "detail": detail,
            "context": {
                "event": context.get("event", "") if context else "",
                "time": context.get("time", "") if context else "",
            },
            "user_phone": user_phone,  # Which Seio user should see this
            "spoken": False,
            "timestamp": time.time(),
        })
        save_replies(replies)
        print(f"[store_reply] Stored successfully, total replies: {len(replies)}")


def get_unspoken_replies(user_phone=None):
    """Get unspoken replies (thread-safe).

    If user_phone is provided, only returns replies for that user.
    """
    with _replies_lock:
        replies = load_replies()
        unspoken = [r for r in replies if not r.get("spoken", False)]
        if user_phone:
            # Filter to only replies for this user
            unspoken = [r for r in unspoken if r.get("user_phone") == user_phone]
        return unspoken


def mark_reply_spoken(reply_id):
    """Mark a reply as spoken (thread-safe). Returns True if found."""
    with _replies_lock:
        replies = load_replies()
        for r in replies:
            if r["id"] == reply_id:
                r["spoken"] = True
                save_replies(replies)
                return True
    return False


def interpret_reply(client, message_body, context=None):
    """Classify an SMS reply using Claude.

    Returns (classification, detail) where classification is one of:
    YES, NO, RESCHEDULE, QUESTION, COUNTER, OTHER.
    """
    context_info = ""
    if context:
        context_info = (
            f"\nContext: The original message sent to this person was: \"{context['last_message']}\"\n"
            f"It was about: {context.get('event', 'unknown')} at {context.get('time', 'unknown time')}.\n"
            f"Message type: {context.get('message_type', 'unknown')}.\n"
            "Use this context to understand what the reply is referring to.\n"
        )

    response = client.messages.create(
        model=MODEL,
        max_tokens=256,
        system=(
            "You interpret SMS replies to a group event invitation (lunch, dinner, hangout, etc.).\n"
            "Classify the reply as exactly one of: YES, NO, RESCHEDULE, QUESTION, COUNTER, OTHER.\n\n"
            "YES = confirmed/accepted. Any reply containing positive words like: "
            "perfect, great, sure, absolutely, yes, yeah, yep, awesome, nice, ok, okay, "
            "of course, definitely, sounds good, down, works for me, I'm in, bet.\n"
            "IMPORTANT: If someone says YES and ALSO suggests a time (e.g. 'sounds great, 10:30?'), "
            "that is STILL YES — not RESCHEDULE. Put the suggested time in 'detail' as 'at X'.\n\n"
            "RESCHEDULE = ONLY when they explicitly say the original plan DOESN'T WORK and suggest a different time. "
            "Must contain negative sentiment about the original. "
            "Examples: 'can't do friday, saturday instead?', 'that time doesn't work, can we do 6 instead?'\n\n"
            "NO = declined. QUESTION = wants more info. "
            "COUNTER = proposing a different activity or format. "
            "OTHER = unclear or unrelated.\n"
            + context_info +
            "CRITICAL: The 'detail' field MUST be written in English.\n"
            "For YES with a suggested time: put time in 'detail' as 'at X' (e.g. 'at 10:30'). Otherwise null.\n"
            "For RESCHEDULE: extract the new proposed time in 'detail' in English.\n"
            "For QUESTION: extract what they are asking about in 'detail' as a short English phrase. "
            "Examples: 'where', 'when', 'what time', 'which restaurant'.\n"
            "For COUNTER: extract what they are proposing instead in 'detail' in English.\n"
            "Respond with ONLY a single valid JSON object. "
            "No explanation, no markdown, no code blocks.\n"
            'Schema: {"classification": "YES"|"NO"|"RESCHEDULE"|"QUESTION"|"COUNTER"|"OTHER", "detail": string|null}'
        ),
        messages=[{"role": "user", "content": message_body}],
    )
    raw = strip_markdown_codeblock(response.content[0].text)
    try:
        result = json.loads(raw)
        return result.get("classification", "OTHER"), result.get("detail")
    except json.JSONDecodeError:
        return "OTHER", None


def _extract_reply_flavor(message):
    """Extract meaningful content from a short reply, stripping leading yes-words."""
    if not message:
        return ""
    msg = message.strip()
    flavor = re.sub(
        r'^(yes|yeah|yep|sure|ok|okay|absolutely|of course|definitely|sounds good|bet|down)\s*[,.]?\s*',
        '', msg, count=1, flags=re.IGNORECASE,
    ).strip().rstrip('.!? ')
    return flavor


def build_speech_text(reply):
    """Format a reply for text-to-speech output."""
    name = reply.get("recipient", "Unknown")
    interpretation = reply.get("interpretation", "OTHER")
    detail = reply.get("detail")
    message = reply.get("message", "")

    if interpretation == "YES":
        flavor = _extract_reply_flavor(message)
        if flavor:
            text = f"{name} said yes, {flavor}."
        elif detail:
            text = f"{name} said yes, {detail.rstrip('.!? ')}."
        else:
            text = f"{name} said yes."
    elif interpretation == "NO":
        text = f"{name} can't make it."
    elif interpretation == "RESCHEDULE":
        new_time = detail if detail else "a different time"
        text = f"{name} wants to reschedule to {new_time}."
    elif interpretation == "QUESTION":
        question = detail if detail else message
        short_questions = {
            "where": "wants to know the location",
            "when": "wants to know when",
            "what time": "is asking what time",
            "which restaurant": "is asking which restaurant",
        }
        cleaned = question.lower().strip("?.! ")
        extended = short_questions.get(cleaned)
        if extended:
            text = f"{name} {extended}."
        else:
            text = f"{name} is asking {question.rstrip('.!? ')}."
    elif interpretation == "COUNTER":
        proposal = detail if detail else message
        text = f"{name} suggests {proposal.rstrip('.!? ')} instead."
    else:
        text = f"{name} replied {message.rstrip('.!? ')}."

    return text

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


def store_reply(recipient, message, interpretation, context, detail=None):
    """Store an interpreted reply (thread-safe)."""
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
            "spoken": False,
            "timestamp": time.time(),
        })
        save_replies(replies)


def get_unspoken_replies():
    """Get all unspoken replies (thread-safe)."""
    with _replies_lock:
        replies = load_replies()
        return [r for r in replies if not r["spoken"]]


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
            "Classify the reply as exactly one of: YES, NO, RESCHEDULE, QUESTION, COUNTER, OTHER.\n"
            "YES = confirmed/accepted. NO = declined. "
            "RESCHEDULE = suggested a different time or day (e.g. 'kan inte fredag, lördag istället?'). "
            "QUESTION = wants more info (e.g. 'vilken restaurang?', 'vart?', 'vilken tid?'). "
            "COUNTER = proposing a different activity or format (e.g. 'hellre middag än lunch', 'kan vi köra bowling istället'). "
            "OTHER = unclear or unrelated.\n"
            + context_info +
            "CRITICAL: The 'detail' field MUST be written in Swedish. NEVER use English.\n"
            "For RESCHEDULE: extract the new proposed time in 'detail' in Swedish.\n"
            "For QUESTION: extract what they are asking about in 'detail' as a short Swedish phrase. "
            "Examples: 'vart', 'när', 'vilken tid', 'vilken restaurang'. "
            "NEVER write English like 'location', 'time', 'asking about location'. Swedish only.\n"
            "For COUNTER: extract what they are proposing instead in 'detail' in Swedish.\n"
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


def build_speech_text(reply):
    """Format a reply for text-to-speech output."""
    name = reply.get("recipient", "Okänd")
    interpretation = reply.get("interpretation", "OTHER")
    detail = reply.get("detail")
    context = reply.get("context", {})
    event = context.get("event", "")
    time_str = context.get("time", "")

    if interpretation == "YES":
        msg = reply.get("message", "").strip()
        msg_clean = re.sub(r'[^\w\s,.\-!?]', '', msg, flags=re.UNICODE).strip() if msg else ""
        if msg_clean:
            text = f"{name} säger {msg_clean}"
        else:
            text = f"{name} sa ja"
    elif interpretation == "NO":
        text = f"{name} kan inte"
    elif interpretation == "RESCHEDULE":
        new_time = detail if detail else "en annan tid"
        text = f"{name} vill byta till {new_time}"
    elif interpretation == "QUESTION":
        question = detail if detail else reply.get("message", "")
        # Rephrase questions so spoken text never ends on a short word
        # (e.g. "vart" causes breathing sounds in ElevenLabs)
        short_questions = {
            "vart": "vill veta var ni ska ses",
            "var": "vill veta var ni ska ses",
            "när": "vill veta när",
            "vilken tid": "frågar vilken tid det blir",
        }
        cleaned = question.lower().strip("?.! ")
        extended = short_questions.get(cleaned)
        if extended:
            text = f"{name} {extended}"
        else:
            text = f"{name} frågar {question}"
    elif interpretation == "COUNTER":
        proposal = detail if detail else reply.get("message", "")
        text = f"{name} föreslår {proposal} istället"
    else:
        text = f"{name} svarade: {reply.get('message', '')}"

    return text

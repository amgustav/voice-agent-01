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
            "Classify the reply as exactly one of: YES, NO, RESCHEDULE, QUESTION, COUNTER, OTHER.\n\n"
            "YES = confirmed/accepted. Any reply containing positive words like: "
            "perfekt, bra, visst, absolut, ja, japp, toppen, grymt, najs, nice, okej, ok, "
            "självklart, klart, sure, funkar, sugen, kommer, ses där, låter bra, kör, det går bra, "
            "det funkar, jag är på, säkert.\n"
            "IMPORTANT: If someone says YES and ALSO suggests a time (e.g. 'blir perfekt, 10:30?'), "
            "that is STILL YES — not RESCHEDULE. Put the suggested time in 'detail' as 'klockan X'.\n\n"
            "RESCHEDULE = ONLY when they explicitly say the original plan DOESN'T WORK and suggest a different time. "
            "Must contain negative sentiment about the original. "
            "Examples: 'kan inte fredag, lördag istället?', 'den tiden funkar inte, kan vi ta 18 istället?'\n\n"
            "NO = declined. QUESTION = wants more info. "
            "COUNTER = proposing a different activity or format. "
            "OTHER = unclear or unrelated.\n"
            + context_info +
            "CRITICAL: The 'detail' field MUST be written in Swedish. NEVER use English.\n"
            "For YES with a suggested time: put time in 'detail' as 'klockan X' (e.g. 'klockan 10:30'). Otherwise null.\n"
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


def _extract_reply_flavor(message):
    """Extract meaningful content from a short reply, stripping leading yes-words."""
    if not message:
        return ""
    msg = message.strip()
    flavor = re.sub(
        r'^(ja|japp|jepp|jo|yes|sure|okej|ok|absolut|visst|självklart)\s*[,.]?\s*',
        '', msg, count=1, flags=re.IGNORECASE,
    ).strip().rstrip('.!? ')
    return flavor


def build_speech_text(reply):
    """Format a reply for text-to-speech output."""
    name = reply.get("recipient", "Okänd")
    interpretation = reply.get("interpretation", "OTHER")
    detail = reply.get("detail")
    message = reply.get("message", "")

    if interpretation == "YES":
        flavor = _extract_reply_flavor(message)
        if flavor:
            text = f"{name} sa ja, {flavor}."
        elif detail:
            text = f"{name} sa ja, {detail.rstrip('.!? ')}."
        else:
            text = f"{name} sa ja."
    elif interpretation == "NO":
        text = f"{name} kan inte."
    elif interpretation == "RESCHEDULE":
        new_time = detail if detail else "en annan tid"
        text = f"{name} vill byta till {new_time}."
    elif interpretation == "QUESTION":
        question = detail if detail else message
        short_questions = {
            "vart": "vill veta var ni ska ses",
            "var": "vill veta var ni ska ses",
            "när": "vill veta när",
            "vilken tid": "frågar vilken tid det blir",
        }
        cleaned = question.lower().strip("?.! ")
        extended = short_questions.get(cleaned)
        if extended:
            text = f"{name} {extended}."
        else:
            text = f"{name} frågar {question.rstrip('.!? ')}."
    elif interpretation == "COUNTER":
        proposal = detail if detail else message
        text = f"{name} föreslår {proposal.rstrip('.!? ')} istället."
    else:
        text = f"{name} svarade {message.rstrip('.!? ')}."

    return text

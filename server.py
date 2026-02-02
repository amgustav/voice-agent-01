import json
import os
import threading
import time

import anthropic
from dotenv import load_dotenv
from flask import Flask, jsonify, request, Response
from twilio.rest import Client

from context import get_recent_context, save_context

load_dotenv()

MODEL = "claude-sonnet-4-5-20250929"

app = Flask(__name__)

REPLIES_FILE = "replies.json"
replies_lock = threading.Lock()


def load_replies():
    if os.path.exists(REPLIES_FILE):
        with open(REPLIES_FILE) as f:
            return json.load(f)
    return []


def save_replies(replies):
    with open(REPLIES_FILE, "w") as f:
        json.dump(replies, f, indent=2)


def store_reply(recipient, message, interpretation, context, detail=None):
    with replies_lock:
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


def load_json(path):
    with open(path) as f:
        return json.load(f)


def lookup_contact(phone_number, contacts):
    digits = ''.join(c for c in phone_number if c.isdigit())
    for name, number in contacts.items():
        contact_digits = ''.join(c for c in number if c.isdigit())
        if contact_digits == digits and digits:
            return name
    return None


def interpret_reply(client, message_body, context=None):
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
            "QUESTION = asking for more info (e.g. 'vilken restaurang?', 'vart?', 'vilken tid?'). "
            "COUNTER = proposing a different activity or format (e.g. 'hellre middag än lunch', 'kan vi köra bowling istället'). "
            "OTHER = unclear or unrelated.\n"
            + context_info +
            "For RESCHEDULE: extract the new proposed time in 'detail'.\n"
            "For QUESTION: extract what they are asking about in 'detail'.\n"
            "For COUNTER: extract what they are proposing instead in 'detail'.\n"
            "Respond with ONLY a single valid JSON object. "
            "No explanation, no markdown, no code blocks.\n"
            'Schema: {"classification": "YES"|"NO"|"RESCHEDULE"|"QUESTION"|"COUNTER"|"OTHER", "detail": string|null}'
        ),
        messages=[{"role": "user", "content": message_body}],
    )
    raw = response.content[0].text.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
    try:
        result = json.loads(raw)
        return result.get("classification", "OTHER"), result.get("detail")
    except json.JSONDecodeError:
        return "OTHER", None


@app.route("/save-context", methods=["POST"])
def save_context_endpoint():
    data = request.get_json()
    print(f"[save-context] Received request: {json.dumps(data)}")
    if not data or "recipient" not in data:
        print("[save-context] Error: missing recipient")
        return {"error": "missing recipient"}, 400

    save_context(
        data["recipient"],
        data.get("message", ""),
        message_type=data.get("message_type", "invite"),
        event=data.get("event"),
        time=data.get("time"),
    )
    print(f"[save-context] Saved context for {data['recipient']}: event={data.get('event')}, time={data.get('time')}")
    return {"status": "ok"}, 200


@app.route("/webhook", methods=["POST"])
def webhook():
    sender = request.form.get("From", "")
    body = request.form.get("Body", "")

    contacts = load_json("contacts.json")
    name = lookup_contact(sender, contacts)
    display_name = name if name else sender

    context = get_recent_context(name) if name else None

    if context:
        print(f"[webhook] Found context for {display_name}: event={context.get('event')}, time={context.get('time')}")
    else:
        print(f"[webhook] No context found for {display_name}")

    claude = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    classification, detail = interpret_reply(claude, body, context=context)

    print(f'[webhook] [{display_name}] replied: "{body}" -> Interpreted as: {classification} (detail: {detail})')

    event_info = ""
    if context:
        event = context.get("event", "")
        time_str = context.get("time", "")
        if event and time_str:
            event_info = f" about {event} {time_str}"
        elif event:
            event_info = f" about {event}"

    if classification == "YES":
        notification = f"{display_name} replied YES{event_info}"
    elif classification == "NO":
        notification = f"{display_name} replied NO{event_info}"
    elif classification == "RESCHEDULE":
        new_time = detail if detail else body
        notification = f"{display_name} vill byta till {new_time} istället"
    elif classification == "QUESTION":
        question = detail if detail else body
        notification = f"{display_name} frågar {question}"
    elif classification == "COUNTER":
        proposal = detail if detail else body
        notification = f"{display_name} föreslår {proposal} istället"
    else:
        notification = f"{display_name} replied: {body}"

    store_reply(display_name, body, classification, context, detail=detail)

    my_number = os.getenv("MY_PHONE_NUMBER")
    if my_number:
        twilio_client = Client(
            os.getenv("TWILIO_ACCOUNT_SID"),
            os.getenv("TWILIO_AUTH_TOKEN"),
        )
        twilio_client.messages.create(
            body=notification,
            from_=os.getenv("TWILIO_PHONE_NUMBER"),
            to=my_number,
        )
        print(f"Notification sent: {notification}")

    twiml = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
    return Response(twiml, content_type="application/xml")


@app.route("/recent-replies", methods=["GET"])
def recent_replies():
    with replies_lock:
        replies = load_replies()
        unspoken = [r for r in replies if not r["spoken"]]
    return jsonify(unspoken)


@app.route("/mark-spoken", methods=["POST"])
def mark_spoken():
    data = request.get_json()
    reply_id = data.get("id") if data else None
    if reply_id is None:
        return {"error": "missing id"}, 400
    with replies_lock:
        replies = load_replies()
        for r in replies:
            if r["id"] == reply_id:
                r["spoken"] = True
                save_replies(replies)
                return {"status": "ok"}, 200
    return {"error": "not found"}, 404


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)

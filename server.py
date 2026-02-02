import json
import os

import anthropic
from dotenv import load_dotenv
from flask import Flask, request, Response
from twilio.rest import Client

from context import get_recent_context, save_context

load_dotenv()

MODEL = "claude-sonnet-4-5-20250929"

app = Flask(__name__)


def load_json(path):
    with open(path) as f:
        return json.load(f)


def lookup_contact(phone_number, contacts):
    for name, number in contacts.items():
        if number == phone_number:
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
        max_tokens=128,
        system=(
            "You interpret SMS replies to a group event invitation (lunch, dinner, hangout, etc.).\n"
            "Classify the reply as exactly one of: YES, NO, RESCHEDULE, OTHER.\n"
            "YES = confirmed/accepted. NO = declined. "
            "RESCHEDULE = suggested a different time or day. "
            "OTHER = unclear or unrelated.\n"
            + context_info +
            "Respond with ONLY a single valid JSON object. "
            "No explanation, no markdown, no code blocks.\n"
            'Schema: {"classification": "YES"|"NO"|"RESCHEDULE"|"OTHER"}'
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
        return result.get("classification", "OTHER")
    except json.JSONDecodeError:
        return "OTHER"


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
    classification = interpret_reply(claude, body, context=context)

    print(f'[webhook] [{display_name}] replied: "{body}" -> Interpreted as: {classification}')

    event_info = ""
    if context:
        event = context.get("event", "")
        time = context.get("time", "")
        if event and time:
            event_info = f" about {event} {time}"
        elif event:
            event_info = f" about {event}"

    if classification == "YES":
        notification = f"{display_name} replied YES{event_info}"
    elif classification == "NO":
        notification = f"{display_name} replied NO{event_info}"
    elif classification == "RESCHEDULE":
        notification = f"{display_name} wants to RESCHEDULE{event_info}: {body}"
    else:
        notification = f"{display_name} replied (OTHER): {body}"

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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)

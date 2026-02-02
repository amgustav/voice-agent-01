import json
import os

import anthropic
from dotenv import load_dotenv
from flask import Flask, jsonify, request, Response
from twilio.rest import Client

from core.contacts import load_json, lookup_contact
from core.messaging import get_recent_context, save_context
from core.replies import (
    get_unspoken_replies,
    interpret_reply,
    mark_reply_spoken,
    store_reply,
)

load_dotenv()

app = Flask(__name__)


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

    if classification == "YES":
        notification = f"{display_name} sa ja"
    elif classification == "NO":
        notification = f"{display_name} kan inte"
    elif classification == "RESCHEDULE":
        new_time = detail if detail else body
        notification = f"{display_name} vill byta till {new_time}"
    elif classification == "QUESTION":
        question = detail if detail else body
        short_questions = {
            "vart": "vill veta var ni ska ses",
            "var": "vill veta var ni ska ses",
            "när": "vill veta när",
            "vilken tid": "frågar vilken tid det blir",
        }
        cleaned = question.lower().strip("?.! ")
        extended = short_questions.get(cleaned)
        if extended:
            notification = f"{display_name} {extended}"
        else:
            notification = f"{display_name} frågar {question}"
    elif classification == "COUNTER":
        proposal = detail if detail else body
        notification = f"{display_name} föreslår {proposal} istället"
    else:
        notification = f"{display_name} svarade: {body}"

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
    return jsonify(get_unspoken_replies())


@app.route("/mark-spoken", methods=["POST"])
def mark_spoken():
    data = request.get_json()
    reply_id = data.get("id") if data else None
    if reply_id is None:
        return {"error": "missing id"}, 400
    if mark_reply_spoken(reply_id):
        return {"status": "ok"}, 200
    return {"error": "not found"}, 404


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)

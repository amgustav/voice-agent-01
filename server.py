import json
import os
import random
import re

import anthropic
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from twilio.rest import Client

from core.contacts import fuzzy_match_contact, load_json, lookup_contact
from core.intent import parse_intent
from core.messaging import (
    generate_message,
    generate_reply,
    get_recent_context,
    save_context,
    send_sms,
)
from core.replies import (
    get_unspoken_replies,
    interpret_reply,
    load_replies,
    mark_reply_spoken,
    store_reply,
)
from core.transcription import transcribe_wav_bytes

load_dotenv()

CONFIRMATIONS = ["Got it", "I hear you", "Got you", "Understood", "On it", "Sure thing", "Alright"]


ABBREVIATIONS = {
    "tmrw": "tomorrow",
    "tmr": "tomorrow",
    "2morrow": "tomorrow",
    "u": "you",
    "ur": "your",
    "r": "are",
    "rn": "right now",
    "idk": "I don't know",
    "lmk": "let me know",
    "omw": "on my way",
    "brb": "be right back",
    "btw": "by the way",
    "nvm": "never mind",
    "pls": "please",
    "plz": "please",
    "thx": "thanks",
    "ty": "thank you",
    "np": "no problem",
    "k": "okay",
    "kk": "okay",
    "gonna": "going to",
    "wanna": "want to",
    "gotta": "got to",
    "cya": "see you",
    "hbu": "how about you",
    "wbu": "what about you",
    "imo": "in my opinion",
    "tbh": "to be honest",
    "ngl": "not gonna lie",
    "fr": "for real",
    "rly": "really",
    "sry": "sorry",
    "w/": "with",
    "w/o": "without",
    "bc": "because",
    "cuz": "because",
    "msg": "message",
    "mins": "minutes",
    "hrs": "hours",
    "sec": "seconds",
    "abt": "about",
}


def expand_abbreviations(text):
    text = re.sub(r'\be\.g\.', 'for example', text)
    text = re.sub(r'\bi\.e\.', 'that is', text)
    text = re.sub(r'\betc\.', 'etcetera', text)
    words = text.split()
    expanded = []
    for word in words:
        clean = word.lower().strip(".,!?")
        if clean in ABBREVIATIONS:
            punct = word[len(clean):] if len(word) > len(clean) else ""
            expanded.append(ABBREVIATIONS[clean] + punct)
        else:
            expanded.append(word)
    return " ".join(expanded)


app = Flask(__name__, template_folder="web/templates", static_folder="web/static")


def _get_claude():
    return anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


def _get_twilio():
    return Client(
        os.getenv("TWILIO_ACCOUNT_SID"),
        os.getenv("TWILIO_AUTH_TOKEN"),
    )


def _get_twilio_number():
    return os.getenv("TWILIO_PHONE_NUMBER")


# --- Web interface routes ---


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/manifest.json")
def manifest():
    return send_from_directory("web/static", "manifest.json", mimetype="application/manifest+json")


@app.route("/icon-192.png")
def icon_192():
    return send_from_directory("web/static", "icon-192.png", mimetype="image/png")


@app.route("/icon-512.png")
def icon_512():
    return send_from_directory("web/static", "icon-512.png", mimetype="image/png")


@app.route("/sw.js")
def service_worker():
    return send_from_directory("web/static", "sw.js", mimetype="application/javascript")


@app.route("/gradient.jpg")
def gradient():
    return send_from_directory("web/static", "gradient.jpg", mimetype="image/jpeg")


@app.route("/speak", methods=["POST"])
def speak_endpoint():
    data = request.get_json()
    text = data.get("text", "").strip() if data else ""
    if not text:
        return jsonify({"error": "no text"}), 400

    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        return jsonify({"error": "ELEVENLABS_API_KEY not set"}), 500

    from elevenlabs.client import ElevenLabs
    client = ElevenLabs(api_key=api_key)
    cleaned = expand_abbreviations(text.rstrip())
    if cleaned and cleaned[-1] not in '.!?':
        cleaned += '...'
    elif cleaned and cleaned[-1] == '.':
        cleaned = cleaned.rstrip('.') + '...'

    print(f"[speak] Text to speak: {text}")
    voice_id = "ygiXC2Oa1BiHksD3WkJZ"
    print(f"[speak] Speaking with voice_id: {voice_id}")
    audio = client.text_to_speech.convert(
        voice_id=voice_id,
        text=cleaned,
        model_id="eleven_multilingual_v2",
        voice_settings={
            "stability": 0.5,
            "similarity_boost": 0.75,
            "style": 0.3,
            "use_speaker_boost": True,
        },
    )
    audio_bytes = b"".join(audio)
    return Response(audio_bytes, content_type="audio/mpeg")


@app.route("/transcribe", methods=["POST"])
def transcribe_audio():
    if "audio" not in request.files:
        return jsonify({"error": "no audio file"}), 400

    audio_file = request.files["audio"]
    wav_bytes = audio_file.read()
    contacts = load_json("contacts.json")
    text = transcribe_wav_bytes(wav_bytes, contacts)

    if not text:
        return jsonify({"error": "could not transcribe", "text": None}), 200

    return jsonify({"text": text})


@app.route("/command", methods=["POST"])
def process_command():
    data = request.get_json()
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"error": "empty command"}), 400

    contacts = load_json("contacts.json")
    voice_profile = load_json("voice_profile.json")
    claude = _get_claude()
    twilio = _get_twilio()
    twilio_number = _get_twilio_number()

    try:
        intent = parse_intent(text, list(contacts.keys()))
    except Exception as e:
        return jsonify({"error": f"failed to parse intent: {e}"}), 500

    intent_type = intent.get("intent_type", "UNKNOWN")

    if intent_type == "REPLY":
        name = intent.get("recipient")
        message_text = intent.get("message", "")
        if not name or not message_text:
            return jsonify({"error": "could not parse reply"}), 400

        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            return jsonify({"error": f"unknown contact: {name}"}), 400

        # Build confirmation from user's words BEFORE sending SMS
        prefix = random.choice(CONFIRMATIONS)
        lower_text = text.lower().strip().rstrip('.')
        if lower_text.startswith(('reply ', 'tell ', 'send ')):
            confirmation = f"{prefix}, I'll {lower_text}."
        else:
            confirmation = f"{prefix}, telling {matched}."

        phone = contacts[matched]
        reply_text = generate_reply(claude, voice_profile, message_text)
        try:
            send_sms(twilio, twilio_number, phone, reply_text)
            save_context(matched, reply_text, message_type="reply")
            return jsonify({
                "status": "sent",
                "type": "reply",
                "recipient": matched,
                "message": reply_text,
                "confirmation": confirmation,
            })
        except Exception as e:
            return jsonify({"error": f"failed to send: {e}"}), 500

    elif intent_type == "INVITE":
        name = intent.get("recipient")
        if not name:
            return jsonify({"error": "no recipient found"}), 400

        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            return jsonify({"error": f"unknown contact: {name}"}), 400

        # Build confirmation from user's words BEFORE sending SMS
        prefix = random.choice(CONFIRMATIONS)
        lower_text = text.lower().strip().rstrip('.')
        if lower_text.startswith(('ask ', 'tell ', 'invite ', 'send ', 'check ')):
            confirmation = f"{prefix}, I'll {lower_text}."
        else:
            confirmation = f"{prefix}, I'll ask {matched} about {intent.get('event', 'that')}."

        message = generate_message(claude, voice_profile, intent)
        phone = contacts[matched]
        try:
            send_sms(twilio, twilio_number, phone, message)
            save_context(matched, message, message_type="invite",
                         event=intent.get("event"), time=intent.get("time"))
            return jsonify({
                "status": "sent",
                "type": "command",
                "message": message,
                "event": intent.get("event"),
                "time": intent.get("time"),
                "sent_to": [matched],
                "errors": [],
                "confirmation": confirmation,
            })
        except Exception as e:
            return jsonify({"error": f"failed to send: {e}"}), 500

    elif intent_type == "CHECK_STATUS":
        name = intent.get("recipient", "")
        matched = fuzzy_match_contact(name, contacts) if name else None

        if not matched:
            return jsonify({"error": f"unknown contact: {name}"}), 400

        all_replies = load_replies()
        contact_replies = [r for r in all_replies if r.get("recipient", "").lower() == matched.lower()]
        print(f"[CHECK_STATUS] Looking for replies from {matched}, found {len(contact_replies)} total replies")

        if contact_replies:
            latest = contact_replies[-1]
            print(f"[CHECK_STATUS] Latest reply: '{latest['message']}' (spoken={latest.get('spoken')})")
            speech = f"{matched} replied: {latest['message']}"
        else:
            speech = f"{matched} hasn't replied yet"

        return jsonify({
            "status": "ok",
            "type": "check_status",
            "recipient": matched,
            "confirmation": speech,
            "speak_skickat": False,
        })

    elif intent_type == "EXIT":
        return jsonify({
            "status": "ok",
            "type": "exit",
            "confirmation": "Closing",
        })

    else:
        return jsonify({"error": "could not understand command"}), 400


@app.route("/replies", methods=["GET"])
def get_replies():
    replies = load_replies()
    return jsonify(replies)


@app.route("/reply", methods=["POST"])
def send_reply():
    data = request.get_json()
    name = data.get("name", "").strip()
    message_intent = data.get("message", "").strip()

    if not name or not message_intent:
        return jsonify({"error": "name and message required"}), 400

    contacts = load_json("contacts.json")
    voice_profile = load_json("voice_profile.json")
    claude = _get_claude()
    twilio = _get_twilio()
    twilio_number = _get_twilio_number()

    matched = fuzzy_match_contact(name, contacts)
    if not matched:
        return jsonify({"error": f"unknown contact: {name}"}), 400

    phone = contacts[matched]
    reply_text = generate_reply(claude, voice_profile, message_intent)

    try:
        send_sms(twilio, twilio_number, phone, reply_text)
        save_context(matched, reply_text, message_type="reply")
        return jsonify({
            "status": "sent",
            "recipient": matched,
            "message": reply_text,
        })
    except Exception as e:
        return jsonify({"error": f"failed to send: {e}"}), 500


# --- Twilio webhook routes ---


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

    claude = _get_claude()
    classification, detail = interpret_reply(claude, body, context=context)

    print(f'[webhook] [{display_name}] replied: "{body}" -> Interpreted as: {classification} (detail: {detail})')

    if classification == "YES":
        notification = f"{display_name} said yes"
    elif classification == "NO":
        notification = f"{display_name} can't make it"
    elif classification == "RESCHEDULE":
        new_time = detail if detail else body
        notification = f"{display_name} wants to reschedule to {new_time}"
    elif classification == "QUESTION":
        question = detail if detail else body
        short_questions = {
            "where": "wants to know the location",
            "when": "wants to know when",
            "what time": "is asking what time",
            "which restaurant": "is asking which restaurant",
        }
        cleaned = question.lower().strip("?.! ")
        extended = short_questions.get(cleaned)
        if extended:
            notification = f"{display_name} {extended}"
        else:
            notification = f"{display_name} is asking {question}"
    elif classification == "COUNTER":
        proposal = detail if detail else body
        notification = f"{display_name} suggests {proposal} instead"
    else:
        notification = f"{display_name} replied: {body}"

    store_reply(display_name, body, classification, context, detail=detail)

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

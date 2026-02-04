import os
import re
import secrets

import anthropic
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, render_template, request, session
from twilio.rest import Client

from core.auth import (
    add_user_contact,
    check_verification_code,
    create_user,
    generate_verification_code,
    get_user,
    get_user_contacts,
    remove_user_contact,
    store_verification_code,
)
from core.contacts import fuzzy_match_contact, load_json, normalize_phone, resolve_recipients
from core.intent import is_actionable, parse_intent, parse_reply_command
from core.messaging import fix_time_format, generate_message, generate_reply, save_context, send_sms
from core.replies import load_replies
from core.transcription import transcribe_wav_bytes

load_dotenv()


def expand_swedish_abbreviations(text):
    text = text.replace('t.ex.', 'till exempel')
    text = text.replace('osv.', 'och så vidare')
    text = re.sub(r'\bkl\.', 'klockan ', text)
    text = re.sub(r'\bkl ', 'klockan ', text)
    text = re.sub(r'\bca\.', 'cirka ', text)
    text = re.sub(r'\bca ', 'cirka ', text)
    text = re.sub(r'\bmkt\b', 'mycket', text)
    text = re.sub(r'\bngn\b', 'någon', text)
    text = re.sub(r'\bngt\b', 'något', text)
    return text


app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", secrets.token_hex(32))


def _get_claude():
    return anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


def _get_twilio():
    return Client(
        os.getenv("TWILIO_ACCOUNT_SID"),
        os.getenv("TWILIO_AUTH_TOKEN"),
    )


def _get_twilio_number():
    return os.getenv("TWILIO_PHONE_NUMBER")


@app.route("/")
def index():
    if "phone" in session and get_user(session["phone"]):
        return redirect("/app")
    return render_template("login.html")


@app.route("/app")
def app_page():
    phone = session.get("phone")
    if not phone:
        return redirect("/")
    user = get_user(phone)
    if not user:
        session.clear()
        return redirect("/")
    return render_template("index.html", user_name=user["name"])


@app.route("/auth/send-code", methods=["POST"])
def auth_send_code():
    data = request.get_json()
    phone = data.get("phone", "").strip() if data else ""
    if not phone:
        return jsonify({"error": "Phone number required"}), 400

    phone = normalize_phone(phone)
    code = generate_verification_code()
    store_verification_code(phone, code)

    twilio = _get_twilio()
    twilio_number = _get_twilio_number()
    try:
        twilio.messages.create(
            body=f"Your Seio code is: {code}",
            from_=twilio_number,
            to=phone,
        )
    except Exception as e:
        return jsonify({"error": f"Could not send SMS: {e}"}), 500

    return jsonify({"status": "sent"})


@app.route("/auth/verify", methods=["POST"])
def auth_verify():
    data = request.get_json()
    phone = normalize_phone(data.get("phone", "").strip()) if data else ""
    code = data.get("code", "").strip() if data else ""

    if not phone or not code:
        return jsonify({"error": "Phone and code required"}), 400

    ok, err = check_verification_code(phone, code)
    if not ok:
        return jsonify({"error": err}), 400

    session["phone"] = phone
    user = get_user(phone)
    if user:
        return jsonify({"status": "ok", "new_user": False, "name": user["name"]})
    return jsonify({"status": "ok", "new_user": True})


@app.route("/auth/set-name", methods=["POST"])
def auth_set_name():
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "Not authenticated"}), 401

    data = request.get_json()
    name = data.get("name", "").strip() if data else ""
    if not name:
        return jsonify({"error": "Name required"}), 400

    create_user(phone, name)
    return jsonify({"status": "ok"})


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


@app.route("/speak", methods=["POST"])
def speak_endpoint():
    """Generate speech audio from text via ElevenLabs."""
    data = request.get_json()
    text = data.get("text", "").strip() if data else ""
    if not text:
        return jsonify({"error": "no text"}), 400

    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        return jsonify({"error": "ELEVENLABS_API_KEY not set"}), 500

    from elevenlabs.client import ElevenLabs
    client = ElevenLabs(api_key=api_key)
    cleaned = expand_swedish_abbreviations(text.rstrip())
    if cleaned and cleaned[-1] not in '.!?':
        cleaned += '.'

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
    """Receive audio blob, return transcription."""
    user_phone = session.get("phone")
    if not user_phone:
        return jsonify({"error": "not authenticated"}), 401

    if "audio" not in request.files:
        return jsonify({"error": "no audio file"}), 400

    audio_file = request.files["audio"]
    wav_bytes = audio_file.read()
    contacts = get_user_contacts(user_phone)
    text = transcribe_wav_bytes(wav_bytes, contacts)

    if not text:
        return jsonify({"error": "could not transcribe", "text": None}), 200

    text = fix_time_format(text)
    return jsonify({"text": text})


@app.route("/command", methods=["POST"])
def process_command():
    """Receive text command, process it, send SMS."""
    user_phone = session.get("phone")
    if not user_phone:
        return jsonify({"error": "not authenticated"}), 401

    data = request.get_json()
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"error": "empty command"}), 400

    contacts = get_user_contacts(user_phone)
    voice_profile = load_json("voice_profile.json")
    claude = _get_claude()
    twilio = _get_twilio()
    twilio_number = _get_twilio_number()

    # Check for reply command (svara [name] [message])
    reply_parsed = parse_reply_command(text)
    if reply_parsed:
        name, message_intent = reply_parsed
        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            return jsonify({"error": f"I don't have a number for {name}. Say 'Add contact {name}' followed by the phone number."}), 400

        phone = contacts[matched]
        reply_text = generate_reply(claude, voice_profile, message_intent)
        lower_text = text.lower().strip().rstrip('.')
        if lower_text.startswith(('reply ', 'tell ', 'send ', 'svara ')):
            confirmation = f"Got it, I'll {lower_text}."
        else:
            confirmation = f"Got it, I'll reply to {matched}."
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

    # Regular command
    try:
        intent = parse_intent(text, list(contacts.keys()))
    except Exception as e:
        print(f"Intent parsing error: {e}")
        return jsonify({"error": "Sorry, I didn't understand that. Try again."}), 400

    intent_type = intent.get("intent_type", "UNKNOWN")

    if intent_type == "ADD_CONTACT":
        contact_name = intent.get("contact_name")
        contact_phone = intent.get("phone_number")
        if not contact_name or not contact_phone:
            return jsonify({"error": "I need a name and phone number"}), 400
        add_user_contact(user_phone, contact_name, contact_phone)
        confirmation = f"Got it, {contact_name} added"
        return jsonify({"status": "ok", "type": "contact_management", "confirmation": confirmation})

    elif intent_type == "LIST_CONTACTS":
        names = sorted(name.capitalize() for name in contacts)
        if not names:
            confirmation = "You have no contacts saved"
        else:
            count = len(names)
            names_str = " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]
            confirmation = f"You have {count} contact{'s' if count != 1 else ''}: {names_str}"
        return jsonify({"status": "ok", "type": "contact_management", "confirmation": confirmation})

    elif intent_type == "REMOVE_CONTACT":
        contact_name = intent.get("contact_name")
        if not contact_name:
            return jsonify({"error": "I need a name to remove"}), 400
        matched, _ = remove_user_contact(user_phone, contact_name)
        if matched:
            confirmation = f"{matched.capitalize()} removed"
        else:
            confirmation = f"I don't have a contact named {contact_name}"
        return jsonify({"status": "ok", "type": "contact_management", "confirmation": confirmation})

    # Handle singular/plural recipient
    recipients = intent.get("recipients") or []
    if not recipients and intent.get("recipient"):
        recipients = [intent["recipient"]]

    resolved, unresolved = resolve_recipients(recipients, contacts)
    if unresolved:
        names_str = ", ".join(unresolved)
        return jsonify({"error": f"I don't have a number for {names_str}. Say 'Add contact' followed by name and phone number."}), 400

    intent["recipients"] = [resolved[r] for r in recipients]
    message = generate_message(claude, voice_profile, intent)

    sent = []
    errors = []
    for recipient in intent["recipients"]:
        phone = contacts[recipient]
        try:
            send_sms(twilio, twilio_number, phone, message)
            save_context(recipient, message, message_type="invite",
                         event=intent.get("event"), time=intent.get("time"))
            sent.append(recipient)
        except Exception as e:
            errors.append(f"{recipient}: {e}")

    names = ", ".join(sent)
    lower_text = text.lower().strip().rstrip('.')
    if lower_text.startswith(('ask ', 'tell ', 'invite ', 'send ', 'reply ', 'check ')):
        confirmation = f"Got it, I'll {lower_text}."
    elif intent.get("event"):
        confirmation = f"Got it, I'll ask {names} about {intent['event']}"
        if intent.get("time"):
            confirmation += f" {intent['time']}"
        confirmation += "."
    else:
        confirmation = f"Got it, sent to {names}."

    return jsonify({
        "status": "sent" if sent else "failed",
        "type": "command",
        "message": message,
        "event": intent.get("event"),
        "time": intent.get("time"),
        "sent_to": sent,
        "errors": errors,
        "confirmation": confirmation,
    })


@app.route("/replies", methods=["GET"])
def get_replies():
    """Return all replies."""
    replies = load_replies()
    return jsonify(replies)


@app.route("/reply", methods=["POST"])
def send_reply():
    """Send a reply (svara command)."""
    user_phone = session.get("phone")
    if not user_phone:
        return jsonify({"error": "not authenticated"}), 401

    data = request.get_json()
    name = data.get("name", "").strip()
    message_intent = data.get("message", "").strip()

    if not name or not message_intent:
        return jsonify({"error": "name and message required"}), 400

    contacts = get_user_contacts(user_phone)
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


if __name__ == "__main__":
    app.run(debug=True, port=5001)

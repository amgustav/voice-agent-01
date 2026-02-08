import json
import os
import random
import re
import secrets
from datetime import timedelta

import anthropic
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, render_template, request, send_from_directory, session
from twilio.rest import Client

from core.auth import (
    add_user_contact,
    check_user_password,
    check_verification_code,
    create_user,
    generate_verification_code,
    get_user,
    get_user_contacts,
    load_users,
    remove_user_contact,
    set_user_password,
    store_verification_code,
    update_user_name,
    user_exists,
    user_has_password,
)
from core.contacts import fuzzy_match_contact, load_json, lookup_contact, normalize_phone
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
from core.message_tracking import lookup_sender_by_twilio_number, track_message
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

# Session configuration
secret_key = os.getenv("SECRET_KEY")
if not secret_key:
    print("WARNING: SECRET_KEY not set! Sessions will not persist across restarts.")
    secret_key = secrets.token_hex(32)
app.secret_key = secret_key
app.permanent_session_lifetime = timedelta(days=30)

# Cookie settings for production (HTTPS)
app.config["SESSION_COOKIE_SECURE"] = os.getenv("FLASK_ENV") == "production" or os.getenv("RAILWAY_ENVIRONMENT") is not None
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def _get_claude():
    return anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


def _get_twilio():
    account_sid = os.getenv("TWILIO_ACCOUNT_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    print(f"[twilio] Initializing client with SID: {account_sid[:10]}... (token: {'set' if auth_token else 'NOT SET'})")
    return Client(account_sid, auth_token)


def _get_twilio_us_number():
    return os.getenv("TWILIO_PHONE_NUMBER")


def _get_twilio_se_number():
    return os.getenv("TWILIO_SE_NUMBER")


def _get_twilio_number_for_recipient(recipient_phone):
    """Select Twilio number to send FROM based on recipient."""
    us_number = _get_twilio_us_number()
    se_number = _get_twilio_se_number()
    recipient_normalized = normalize_phone(recipient_phone)

    print(f"[twilio] Selecting FROM number for recipient: {recipient_phone}")
    print(f"[twilio] US number: {us_number}, SE number: {se_number}")

    # If sending TO one of our Twilio numbers, use the OTHER one
    if recipient_normalized == normalize_phone(us_number or ""):
        print(f"[twilio] Recipient is US Twilio, using SE: {se_number}")
        return se_number
    if recipient_normalized == normalize_phone(se_number or ""):
        print(f"[twilio] Recipient is SE Twilio, using US: {us_number}")
        return us_number

    # Otherwise, pick by country code
    if recipient_phone.startswith("+1"):
        print(f"[twilio] Recipient is +1, using US: {us_number}")
        return us_number
    print(f"[twilio] Recipient is non-US, using SE: {se_number}")
    return se_number


def _get_twilio_number_for_verification(user_phone):
    """Select Twilio number for verification SMS, avoiding same from/to."""
    us_number = normalize_phone(_get_twilio_us_number() or "")
    se_number = normalize_phone(_get_twilio_se_number() or "")
    user_normalized = normalize_phone(user_phone)

    # If user is logging in with a Twilio number, use the other one
    if user_normalized == us_number:
        return _get_twilio_se_number()
    if user_normalized == se_number:
        return _get_twilio_us_number()

    # Otherwise: +1 → US number, else → Swedish number
    if user_phone.startswith("+1"):
        return _get_twilio_us_number()
    return _get_twilio_se_number()


# --- Web interface routes ---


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
    twilio_number = _get_twilio_number_for_verification(phone)
    print(f"[send-code] Sending verification to {phone} from {twilio_number}")
    try:
        message = twilio.messages.create(
            body=f"Your Seio code is: {code}",
            from_=twilio_number,
            to=phone,
        )
        print(f"[send-code] SMS sent successfully: {message.sid}")
    except Exception as e:
        print(f"[send-code] ERROR sending SMS: {str(e)}")
        print(f"[send-code] FROM: {twilio_number}, TO: {phone}")
        import traceback
        traceback.print_exc()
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

    session.permanent = True
    session["phone"] = phone
    user = get_user(phone)
    if user:
        return jsonify({"status": "ok", "new_user": False, "name": user["name"], "phone": phone})
    return jsonify({"status": "ok", "new_user": True, "phone": phone})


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


@app.route("/auth/check-user", methods=["POST"])
def auth_check_user():
    """Check if phone number is registered and has password."""
    data = request.get_json()
    phone = data.get("phone", "").strip() if data else ""
    if not phone:
        return jsonify({"error": "Phone number required"}), 400

    phone = normalize_phone(phone)
    exists = user_exists(phone)
    has_password = user_has_password(phone) if exists else False

    return jsonify({
        "exists": exists,
        "has_password": has_password,
    })


@app.route("/auth/login", methods=["POST"])
def auth_login():
    """Password login for existing users."""
    data = request.get_json()
    phone = data.get("phone", "").strip() if data else ""
    password = data.get("password", "") if data else ""

    if not phone or not password:
        return jsonify({"error": "Phone and password required"}), 400

    phone = normalize_phone(phone)
    ok, err = check_user_password(phone, password)
    if not ok:
        return jsonify({"error": err}), 401

    session.permanent = True
    session["phone"] = phone
    user = get_user(phone)
    return jsonify({"status": "ok", "name": user["name"], "phone": phone})


@app.route("/auth/set-password", methods=["POST"])
def auth_set_password():
    """Set password after SMS verification for new users."""
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "Not authenticated"}), 401

    data = request.get_json()
    password = data.get("password", "") if data else ""
    if not password:
        return jsonify({"error": "Password required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400

    set_user_password(phone, password)
    user = get_user(phone)
    return jsonify({"status": "ok", "phone": phone, "name": user.get("name", "")})


@app.route("/auth/forgot-password", methods=["POST"])
def auth_forgot_password():
    """Send SMS code for password reset."""
    data = request.get_json()
    phone = data.get("phone", "").strip() if data else ""
    if not phone:
        return jsonify({"error": "Phone number required"}), 400

    phone = normalize_phone(phone)
    if not user_exists(phone):
        return jsonify({"error": "No account found with this number"}), 404

    code = generate_verification_code()
    store_verification_code(phone, code)

    twilio = _get_twilio()
    twilio_number = _get_twilio_number_for_verification(phone)
    try:
        twilio.messages.create(
            body=f"Your Seio password reset code is: {code}",
            from_=twilio_number,
            to=phone,
        )
    except Exception as e:
        return jsonify({"error": f"Could not send SMS: {e}"}), 500

    return jsonify({"status": "sent"})


@app.route("/auth/reset-password", methods=["POST"])
def auth_reset_password():
    """Reset password after SMS verification."""
    data = request.get_json()
    phone = data.get("phone", "").strip() if data else ""
    code = data.get("code", "").strip() if data else ""
    password = data.get("password", "") if data else ""

    if not phone or not code or not password:
        return jsonify({"error": "Phone, code, and password required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400

    phone = normalize_phone(phone)
    ok, err = check_verification_code(phone, code)
    if not ok:
        return jsonify({"error": err}), 400

    set_user_password(phone, password)
    session.permanent = True
    session["phone"] = phone
    user = get_user(phone)
    return jsonify({"status": "ok", "name": user["name"], "phone": phone})


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


@app.route("/profile")
def profile_page():
    phone = session.get("phone")
    if not phone:
        return redirect("/")
    user = get_user(phone)
    if not user:
        session.clear()
        return redirect("/")
    return render_template("profile.html", user_name=user["name"], user_phone=phone)


@app.route("/contacts")
def contacts_page():
    phone = session.get("phone")
    if not phone:
        return redirect("/")
    user = get_user(phone)
    if not user:
        session.clear()
        return redirect("/")
    return render_template("contacts.html", user_name=user["name"])


@app.route("/api/profile/update", methods=["POST"])
def api_update_profile():
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "not authenticated"}), 401
    data = request.get_json()
    name = data.get("name", "").strip() if data else ""
    if not name:
        return jsonify({"error": "Name required"}), 400
    update_user_name(phone, name)
    return jsonify({"status": "ok"})


@app.route("/api/contacts", methods=["GET"])
def api_list_contacts():
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "not authenticated"}), 401
    contacts = get_user_contacts(phone)
    contact_list = [{"name": n, "phone": p} for n, p in sorted(contacts.items())]
    return jsonify(contact_list)


@app.route("/api/contacts/add", methods=["POST"])
def api_add_contact():
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "not authenticated"}), 401
    data = request.get_json()
    name = data.get("name", "").strip() if data else ""
    contact_phone = data.get("phone", "").strip() if data else ""
    if not name or not contact_phone:
        return jsonify({"error": "Name and phone required"}), 400
    add_user_contact(phone, name, contact_phone)
    return jsonify({"status": "ok"})


@app.route("/api/contacts/delete", methods=["POST"])
def api_delete_contact():
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "not authenticated"}), 401
    data = request.get_json()
    name = data.get("name", "").strip() if data else ""
    if not name:
        return jsonify({"error": "Name required"}), 400
    matched, _ = remove_user_contact(phone, name)
    if matched:
        return jsonify({"status": "ok"})
    return jsonify({"error": "Contact not found"}), 404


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
    phone = session.get("phone")
    if not phone:
        return jsonify({"error": "not authenticated"}), 401

    if "audio" not in request.files:
        return jsonify({"error": "no audio file"}), 400

    audio_file = request.files["audio"]
    wav_bytes = audio_file.read()
    contacts = get_user_contacts(phone)
    text = transcribe_wav_bytes(wav_bytes, contacts)

    if not text:
        return jsonify({"error": "could not transcribe", "text": None}), 200

    return jsonify({"text": text})


@app.route("/command", methods=["POST"])
def process_command():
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

    try:
        intent = parse_intent(text, list(contacts.keys()))
    except Exception as e:
        return jsonify({"error": f"failed to parse intent: {e}"}), 500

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

    elif intent_type == "REPLY":
        name = intent.get("recipient")
        message_text = intent.get("message", "")
        if not name or not message_text:
            return jsonify({"error": "I couldn't understand that reply. Try 'Tell [name] [your message]'."}), 400

        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            return jsonify({"error": "I don't recognize that name. Tap the contacts button to add friends, or say 'show my contacts' to see who you have."}), 400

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
            twilio_number = _get_twilio_number_for_recipient(phone)
            message_sid = send_sms(twilio, twilio_number, phone, reply_text)
            user = get_user(user_phone)
            user_name = user.get("name", "") if user else ""
            track_message(message_sid, user_phone, user_name, phone, twilio_number)
            save_context(matched, reply_text, message_type="reply",
                         user_phone=user_phone, recipient_phone=phone)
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
            return jsonify({"error": "I didn't catch who you want to message. Try 'Ask [name] about [something]'."}), 400

        matched = fuzzy_match_contact(name, contacts)
        if not matched:
            return jsonify({"error": "I don't recognize that name. Tap the contacts button to add friends, or say 'show my contacts' to see who you have."}), 400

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
            twilio_number = _get_twilio_number_for_recipient(phone)
            message_sid = send_sms(twilio, twilio_number, phone, message)
            user = get_user(user_phone)
            user_name = user.get("name", "") if user else ""
            track_message(message_sid, user_phone, user_name, phone, twilio_number)
            save_context(matched, message, message_type="invite",
                         event=intent.get("event"), time=intent.get("time"),
                         user_phone=user_phone, recipient_phone=phone)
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
            return jsonify({"error": "I don't recognize that name. Tap the contacts button to add friends, or say 'show my contacts' to see who you have."}), 400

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
        return jsonify({"error": "Sorry, I didn't catch that. Try something like 'Ask [name] if they want to grab coffee tomorrow'."}), 400


@app.route("/replies", methods=["GET"])
def get_replies():
    """Get unspoken replies for the logged-in user."""
    user_phone = session.get("phone")
    if not user_phone:
        return jsonify([])  # No user logged in, return empty

    # Get unspoken replies for this user
    replies = get_unspoken_replies(user_phone)
    if replies:
        print(f"[replies] User {user_phone} has {len(replies)} unspoken replies")
        for r in replies:
            print(f"[replies]   - From: {r.get('recipient')}, stored for: {r.get('user_phone')}")
    return jsonify(replies)


@app.route("/api/suggestions", methods=["POST"])
def get_suggestions():
    """Generate quick reply suggestions for an incoming message."""
    user_phone = session.get("phone")
    if not user_phone:
        return jsonify({"error": "not authenticated"}), 401

    data = request.get_json()
    sender = data.get("sender", "").strip()
    message = data.get("message", "").strip()

    if not sender or not message:
        return jsonify({"suggestions": []})

    claude = _get_claude()
    try:
        response = claude.messages.create(
            model="claude-sonnet-4-5-20250929",
            max_tokens=150,
            system=(
                "Generate 4 short, casual reply suggestions for an incoming text message. "
                "Each suggestion should be 2-5 words max, like quick text replies. "
                "Make them natural, varied (mix of positive, negative, clarifying, and casual). "
                "Return ONLY a JSON array of 4 strings, no explanation. "
                "Example: [\"Yeah sounds good\", \"Can't today\", \"What time?\", \"Let me check\"]"
            ),
            messages=[{"role": "user", "content": f"Message from {sender}: \"{message}\""}],
        )
        raw = response.content[0].text.strip()
        # Parse JSON array
        import json as json_module
        suggestions = json_module.loads(raw)
        if isinstance(suggestions, list) and len(suggestions) >= 3:
            return jsonify({"suggestions": suggestions[:4]})
    except Exception as e:
        print(f"[suggestions] Error generating suggestions: {e}")

    # Fallback suggestions
    return jsonify({"suggestions": ["Sounds good", "Can't right now", "What time?", "Let me check"]})


@app.route("/reply", methods=["POST"])
def send_reply():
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

    matched = fuzzy_match_contact(name, contacts)
    if not matched:
        return jsonify({"error": "I don't recognize that name. Tap the contacts button to add friends, or say 'show my contacts' to see who you have."}), 400

    phone = contacts[matched]
    reply_text = generate_reply(claude, voice_profile, message_intent)

    try:
        twilio_number = _get_twilio_number_for_recipient(phone)
        message_sid = send_sms(twilio, twilio_number, phone, reply_text)
        user = get_user(user_phone)
        user_name = user.get("name", "") if user else ""
        track_message(message_sid, user_phone, user_name, phone, twilio_number)
        save_context(matched, reply_text, message_type="reply",
                     user_phone=user_phone, recipient_phone=phone)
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
        user_phone=data.get("user_phone"),
        recipient_phone=data.get("recipient_phone"),
    )
    print(f"[save-context] Saved context for {data['recipient']}: event={data.get('event')}, time={data.get('time')}")
    return {"status": "ok"}, 200


def _is_twilio_number(phone):
    """Check if a phone number is one of our Twilio numbers."""
    twilio_numbers = [
        normalize_phone(_get_twilio_us_number() or ""),
        normalize_phone(_get_twilio_se_number() or ""),
    ]
    return normalize_phone(phone) in twilio_numbers


@app.route("/webhook", methods=["POST"])
def webhook():
    """Handle incoming SMS from Twilio."""
    sender = request.form.get("From", "")  # Who sent the SMS
    to_number = request.form.get("To", "")  # The number that received the SMS
    body = request.form.get("Body", "")

    print(f"[webhook] Incoming SMS from {sender} to {to_number}: {body}")

    # Normalize phone numbers
    sender_normalized = normalize_phone(sender)
    to_normalized = normalize_phone(to_number)

    user_phone = None
    display_name = sender
    context = None

    # PRIMARY: Find user whose phone matches the TO number
    # This is the Seio user who should receive this message
    users = load_users()
    if to_normalized in users:
        user_phone = to_normalized
        print(f"[webhook] Message is FOR user: {user_phone}")

        # Check if sender is a Twilio number (message sent through Seio by another user)
        if _is_twilio_number(sender_normalized):
            # Look up who originally sent this message
            tracking_info = lookup_sender_by_twilio_number(sender_normalized, to_normalized)
            if tracking_info:
                display_name = tracking_info.get("from_user_name", sender)
                print(f"[webhook] Sender is {display_name} (via Seio tracking)")
        else:
            # Look up sender in this user's contacts for display name
            user_contacts = users[user_phone].get("contacts", {})
            for contact_name, contact_phone in user_contacts.items():
                if normalize_phone(contact_phone) == sender_normalized:
                    display_name = contact_name.capitalize()
                    print(f"[webhook] Sender is {display_name} from user's contacts")
                    break

        # Try to get context for this conversation
        context = get_recent_context(sender_normalized)

    # FALLBACK: Try context-based lookup (for replies to messages we sent)
    if not user_phone:
        context = get_recent_context(sender_normalized)
        if context:
            user_phone = context.get("user_phone")
            display_name = context.get("recipient_name", sender)
            print(f"[webhook] Found user via context: {user_phone}, sender: {display_name}")

    # FALLBACK 2: Search all users' contacts for the sender
    if not user_phone:
        for phone, user_data in users.items():
            contacts = user_data.get("contacts", {})
            for contact_name, contact_phone in contacts.items():
                if normalize_phone(contact_phone) == sender_normalized:
                    user_phone = phone
                    display_name = contact_name.capitalize()
                    print(f"[webhook] Found sender {display_name} in user {phone}'s contacts")
                    break
            if user_phone:
                break

    if not user_phone:
        print(f"[webhook] No Seio user found for message from {sender} to {to_number}")

    # Determine if this is a reply (has context) or a new incoming message
    if context:
        # This is a reply to something we sent - interpret it
        claude = _get_claude()
        classification, detail = interpret_reply(claude, body, context=context)
        print(f'[webhook] [{display_name}] replied: "{body}" -> Interpreted as: {classification} (detail: {detail})')
    else:
        # This is a new incoming message - don't interpret, just pass through
        classification = "MESSAGE"
        detail = None
        print(f'[webhook] [{display_name}] sent message: "{body}"')

    # Store the message with user association
    store_reply(display_name, body, classification, context, detail=detail, user_phone=user_phone)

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

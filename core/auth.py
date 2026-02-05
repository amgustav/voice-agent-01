import json
import os
import random
import time

import bcrypt

from core.contacts import fuzzy_match_contact, normalize_phone

USERS_FILE = "users.json"

# In-memory store for verification codes: phone -> {"code": str, "expires": float}
_verification_codes = {}


def ensure_users_file():
    if not os.path.exists(USERS_FILE):
        with open(USERS_FILE, "w") as f:
            json.dump({}, f)


def load_users():
    ensure_users_file()
    with open(USERS_FILE) as f:
        return json.load(f)


def save_users(users):
    with open(USERS_FILE, "w") as f:
        json.dump(users, f, indent=2)


def get_user(phone):
    users = load_users()
    return users.get(phone)


def create_user(phone, name):
    users = load_users()
    users[phone] = {"name": name, "contacts": {}}
    save_users(users)
    return users[phone]


def update_user_name(phone, name):
    users = load_users()
    user = users.get(phone)
    if not user:
        return False
    user["name"] = name
    save_users(users)
    return True


def get_user_twilio_number(phone):
    user = get_user(phone)
    if not user:
        return None
    return user.get("twilio_number")


def set_user_twilio_number(phone, twilio_number):
    users = load_users()
    user = users.get(phone)
    if not user:
        return False
    user["twilio_number"] = normalize_phone(twilio_number)
    save_users(users)
    return True


def get_user_contacts(phone):
    user = get_user(phone)
    return user.get("contacts", {}) if user else {}


def add_user_contact(phone, contact_name, contact_phone):
    users = load_users()
    user = users.get(phone)
    if not user:
        return {}
    user["contacts"][contact_name.lower()] = normalize_phone(contact_phone)
    save_users(users)
    return user["contacts"]


def remove_user_contact(phone, contact_name):
    users = load_users()
    user = users.get(phone)
    if not user:
        return None, {}
    matched = fuzzy_match_contact(contact_name, user["contacts"])
    if matched:
        del user["contacts"][matched]
        save_users(users)
        return matched, user["contacts"]
    return None, user.get("contacts", {})


def generate_verification_code():
    return f"{random.randint(100000, 999999)}"


def store_verification_code(phone, code):
    _verification_codes[phone] = {"code": code, "expires": time.time() + 300}


def check_verification_code(phone, code):
    stored = _verification_codes.get(phone)
    if not stored:
        return False, "No code sent to this number"
    if time.time() > stored["expires"]:
        del _verification_codes[phone]
        return False, "Code expired"
    if stored["code"] != code:
        return False, "Invalid code"
    del _verification_codes[phone]
    return True, None


def user_exists(phone):
    """Check if a user exists for this phone number."""
    return get_user(phone) is not None


def user_has_password(phone):
    """Check if user has a password set."""
    user = get_user(phone)
    if not user:
        return False
    return bool(user.get("password_hash"))


def set_user_password(phone, password):
    """Hash and store password for user."""
    users = load_users()
    user = users.get(phone)
    if not user:
        return False
    password_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
    user["password_hash"] = password_hash.decode("utf-8")
    save_users(users)
    return True


def check_user_password(phone, password):
    """Verify password for user. Returns (success, error_message)."""
    user = get_user(phone)
    if not user:
        return False, "User not found"
    password_hash = user.get("password_hash")
    if not password_hash:
        return False, "No password set"
    if bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8")):
        return True, None
    return False, "Incorrect password"

import json
import os
from datetime import datetime, timedelta

CONTEXT_FILE = "context.json"


def _load_context():
    if not os.path.exists(CONTEXT_FILE):
        return {}
    with open(CONTEXT_FILE) as f:
        return json.load(f)


def _save_to_file(data):
    with open(CONTEXT_FILE, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def save_context(recipient, message, message_type="invite", event=None, time=None):
    data = _load_context()
    data[recipient] = {
        "last_message": message,
        "message_type": message_type,
        "event": event,
        "time": time,
        "sent_at": datetime.now().isoformat(),
    }
    _save_to_file(data)


def get_recent_context(recipient, max_age_hours=72):
    data = _load_context()
    entry = data.get(recipient)
    if not entry:
        return None
    sent_at = datetime.fromisoformat(entry["sent_at"])
    if datetime.now() - sent_at > timedelta(hours=max_age_hours):
        return None
    return entry


def clear_old_context(max_age_hours=72):
    data = _load_context()
    now = datetime.now()
    cleaned = {}
    for recipient, entry in data.items():
        sent_at = datetime.fromisoformat(entry["sent_at"])
        if now - sent_at <= timedelta(hours=max_age_hours):
            cleaned[recipient] = entry
    _save_to_file(cleaned)

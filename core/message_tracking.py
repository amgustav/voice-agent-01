"""Track sent messages to identify sender when replies come from Twilio numbers."""

import json
import os
import threading
import time

TRACKING_FILE = "message_tracking.json"
_tracking_lock = threading.Lock()


def _load_tracking():
    """Load tracking data from file."""
    if os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE) as f:
            return json.load(f)
    return {}


def _save_tracking(data):
    """Save tracking data to file."""
    with open(TRACKING_FILE, "w") as f:
        json.dump(data, f, indent=2)


def track_message(message_sid, from_user_phone, from_user_name, to_phone, twilio_number):
    """Track a sent message for later lookup.

    Args:
        message_sid: Twilio message SID
        from_user_phone: The Seio user's phone number
        from_user_name: The Seio user's name
        to_phone: The recipient's phone number
        twilio_number: The Twilio number used to send
    """
    with _tracking_lock:
        data = _load_tracking()
        data[message_sid] = {
            "from_user_phone": from_user_phone,
            "from_user_name": from_user_name,
            "to_phone": to_phone,
            "twilio_number": twilio_number,
            "timestamp": time.time(),
        }
        _save_tracking(data)


def lookup_sender_by_twilio_number(twilio_number, recipient_phone, max_age_hours=72):
    """Find the original sender when a message comes FROM a Twilio number.

    When Milo replies to a message that Alex sent via Seio, the reply
    comes FROM Milo's phone TO the Twilio number. We need to find Alex
    (who originally sent to Milo from that Twilio number).

    Args:
        twilio_number: The Twilio number the reply was sent TO
        recipient_phone: The phone that sent the reply (was original recipient)
        max_age_hours: Only look at messages within this time window

    Returns:
        dict with from_user_phone and from_user_name, or None if not found
    """
    with _tracking_lock:
        data = _load_tracking()
        cutoff = time.time() - (max_age_hours * 3600)

        # Find the most recent message sent FROM this Twilio number TO recipient_phone
        best_match = None
        best_time = 0

        for sid, info in data.items():
            if info.get("twilio_number") == twilio_number and \
               info.get("to_phone") == recipient_phone and \
               info.get("timestamp", 0) > cutoff:
                if info.get("timestamp", 0) > best_time:
                    best_match = info
                    best_time = info.get("timestamp", 0)

        if best_match:
            return {
                "from_user_phone": best_match.get("from_user_phone"),
                "from_user_name": best_match.get("from_user_name"),
            }
        return None


def cleanup_old_tracking(max_age_hours=168):
    """Remove tracking entries older than max_age_hours (default 7 days)."""
    with _tracking_lock:
        data = _load_tracking()
        cutoff = time.time() - (max_age_hours * 3600)
        cleaned = {sid: info for sid, info in data.items()
                   if info.get("timestamp", 0) > cutoff}
        _save_tracking(cleaned)

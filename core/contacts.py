import json
import os
import re

CONTACTS_FILE = "contacts.json"


def ensure_contacts_file(path=CONTACTS_FILE):
    """Create contacts.json with empty object if it doesn't exist."""
    if not os.path.exists(path):
        with open(path, "w") as f:
            json.dump({}, f)


def load_json(path):
    """Load and return a JSON file."""
    with open(path) as f:
        return json.load(f)


def save_contacts(contacts, path=CONTACTS_FILE):
    """Write contacts dict to file."""
    with open(path, "w") as f:
        json.dump(contacts, f, indent=2)


def normalize_phone(phone):
    """Normalize a phone number to E.164-ish format."""
    digits = re.sub(r"[^\d+]", "", phone)
    if digits.startswith("+"):
        return digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    return "+" + digits


def add_contact(name, phone, path=CONTACTS_FILE):
    """Add a contact and save. Returns updated contacts dict."""
    contacts = load_json(path)
    contacts[name.lower()] = normalize_phone(phone)
    save_contacts(contacts, path)
    return contacts


def remove_contact(name, path=CONTACTS_FILE):
    """Remove a contact by name. Returns (matched_name, updated_contacts) or (None, contacts)."""
    contacts = load_json(path)
    matched = fuzzy_match_contact(name, contacts)
    if matched:
        del contacts[matched]
        save_contacts(contacts, path)
        return matched, contacts
    return None, contacts


def list_contact_names(contacts):
    """Return sorted list of contact names with first letter capitalized."""
    return sorted(name.capitalize() for name in contacts)


def fuzzy_match_contact(word, contacts):
    """Match a misheard name to a known contact using prefix similarity."""
    word = word.lower()
    contact_names = {name.lower(): name for name in contacts}
    if word in contact_names:
        return contact_names[word]
    for name, original in contact_names.items():
        prefix = word[:3] if len(word) >= 3 else word
        if len(prefix) >= 3 and (name.startswith(prefix) or word.startswith(name[:3])):
            return original
    return None


def resolve_recipients(recipients, contacts):
    """Resolve recipient names using fuzzy matching.

    Returns (resolved_dict, unresolved_list).
    """
    resolved = {}
    unresolved = []
    for name in recipients:
        if name in contacts:
            resolved[name] = name
        else:
            match = fuzzy_match_contact(name, contacts)
            if match:
                resolved[name] = match
            else:
                unresolved.append(name)
    return resolved, unresolved


def lookup_contact(phone_number, contacts):
    """Match a phone number to a contact name."""
    digits = ''.join(c for c in phone_number if c.isdigit())
    for name, number in contacts.items():
        contact_digits = ''.join(c for c in number if c.isdigit())
        if contact_digits == digits and digits:
            return name
    return None

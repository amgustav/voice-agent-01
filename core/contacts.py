import json


def load_json(path):
    """Load and return a JSON file."""
    with open(path) as f:
        return json.load(f)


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

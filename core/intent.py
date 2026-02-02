import json
import re

from core.contacts import fuzzy_match_contact

MODEL = "claude-sonnet-4-5-20250929"
EXIT_WORDS = {"avsluta", "sluta", "quit"}
COMMAND_WORDS = {"fråga", "fraga", "svara", "svar", "avsluta", "sluta", "skicka", "meddela", "säg"}


def strip_markdown_codeblock(text):
    """Remove markdown code block wrapping from text."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def parse_intent(client, user_input):
    """Extract structured intent from casual text using Claude.

    Returns dict with keys: event, time, recipients.
    """
    response = client.messages.create(
        model=MODEL,
        max_tokens=256,
        system=(
            "You extract structured intent from casual text messages.\n"
            "Respond with ONLY a single valid JSON object. "
            "No explanation, no markdown, no code blocks, no extra text.\n"
            "Schema: {\"event\": string, \"time\": string, \"recipients\": [string]}\n"
            "Recipient names should be lowercase. "
            "If no time is mentioned, set time to null. "
            "If no event is clear, use the full input as the event.\n"
            "The event field MUST be a noun phrase suitable for use after 'om' in Swedish. "
            "Use nouns, not verbs: 'lunch' not 'luncha', 'middag' not 'äta middag', "
            "'padel' not 'spela padel'."
        ),
        messages=[{"role": "user", "content": user_input}],
    )
    raw = strip_markdown_codeblock(response.content[0].text)
    return json.loads(raw)


def parse_reply_command(text):
    """Parse 'svara/svar/säg till/meddela/skicka till [name] [message]' from text.

    Returns (name, message) or None.
    """
    text = text.replace(",", "").strip()
    match = re.search(r"(?i)(?:svara|svar|säg\s+till|meddela|skicka\s+till)\s+(\w+)\s+(.+)", text)
    if match:
        return match.group(1).lower(), match.group(2)
    return None


def is_actionable(text, contacts):
    """Check if text contains a known contact name or command word."""
    words = text.strip().lower().rstrip(".!?,").split()
    for word in words:
        if word in COMMAND_WORDS:
            return True
        if fuzzy_match_contact(word, contacts):
            return True
    return False


def is_exit_command(text):
    """Check if text contains an exit word."""
    words = text.strip().lower().split()
    return any(word in EXIT_WORDS for word in words)

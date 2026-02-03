import json
import os
import re

import anthropic
from dotenv import load_dotenv

from core.contacts import fuzzy_match_contact

load_dotenv()

MODEL = "claude-sonnet-4-20250514"
EXIT_WORDS = {"quit", "exit", "stop", "close"}
COMMAND_WORDS = {"ask", "tell", "reply", "send", "message", "check", "invite", "text", "quit", "exit", "stop"}

claude = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


def strip_markdown_codeblock(text):
    """Remove markdown code block wrapping from text."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def parse_intent(text, contacts_list):
    """
    Use Claude to understand ANY user utterance and extract intent.
    """
    contacts_str = ", ".join(contacts_list)

    prompt = f"""You are an assistant that interprets voice commands for a social coordination app.

The user said: "{text}"

Available contacts: {contacts_str}

Analyze what the user wants to do and respond in JSON format:

{{
    "intent_type": "INVITE" | "REPLY" | "CHECK_STATUS" | "EXIT" | "UNKNOWN",
    "recipient": "contact name or null",
    "event": "activity (lunch, coffee, dinner, drinks, hangout, party, etc) or null",
    "time": "time (today, tomorrow, on friday, tonight, etc) or null",
    "message": "exact message to send for REPLY, or null",
    "confidence": "HIGH" | "MEDIUM" | "LOW"
}}

Rules:
- "ask X about Y" = INVITE
- "tell X if we can/if he wants/if she can" = INVITE (asking about activity)
- "tell X that [message]" = REPLY (send exact message)
- "reply to X [message]" = REPLY (send exact message)
- "check if X replied" / "has X replied" = CHECK_STATUS
- "quit" / "exit" / "stop" = EXIT

For INVITE: understand the activity and time, do not generate a message.
For REPLY: extract EXACTLY what the user wants to say, do not change the words.

Examples:
- "ask gustav if he wants to grab coffee tomorrow" -> INVITE, event=coffee, time=tomorrow
- "tell gustav sounds great see you there" -> REPLY, message="sounds great see you there"
- "reply to anna that works perfectly" -> REPLY, message="that works perfectly"
- "ask erik about lunch on friday" -> INVITE, event=lunch, time=friday
"""

    response = claude.messages.create(
        model=MODEL,
        max_tokens=500,
        messages=[{"role": "user", "content": prompt}]
    )

    raw = strip_markdown_codeblock(response.content[0].text)
    # Extract just the JSON object — Claude may add extra text
    start = raw.find('{')
    end = raw.rfind('}')
    if start != -1 and end != -1:
        raw = raw[start:end + 1]
    return json.loads(raw)


def parse_reply_command(text):
    """Check if text is a direct reply command. Returns (name, message) or None."""
    match = re.match(r'^(?:reply\s+to|svara)\s+(\w+)\s+(.+)$', text.strip(), re.IGNORECASE)
    if match:
        return match.group(1), match.group(2)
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

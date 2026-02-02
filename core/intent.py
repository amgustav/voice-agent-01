import json
import os

import anthropic
from dotenv import load_dotenv

from core.contacts import fuzzy_match_contact

load_dotenv()

MODEL = "claude-sonnet-4-20250514"
EXIT_WORDS = {"avsluta", "sluta", "stäng", "quit"}
COMMAND_WORDS = {"fråga", "fraga", "svara", "svar", "avsluta", "sluta", "skicka", "meddela", "säg", "be", "kolla", "har"}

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

    prompt = f"""Du är en assistent som tolkar svenska röstkommandon för en social koordinerings-app.

Användaren sa: "{text}"

Tillgängliga kontakter: {contacts_str}

Analysera vad användaren vill göra och svara i JSON-format:

{{
    "intent_type": "INVITE" | "REPLY" | "CHECK_STATUS" | "EXIT" | "UNKNOWN",
    "recipient": "kontaktnamn eller null",
    "event": "aktivitet (lunch, kaffe, middag, fika, hänga, fest, etc) eller null",
    "time": "tid (idag, imorgon, på fredag, ikväll, etc) eller null",
    "message": "exakt meddelande att skicka för REPLY, eller null",
    "confidence": "HIGH" | "MEDIUM" | "LOW"
}}

Regler:
- "fråga X om Y" = INVITE
- "säg till X om vi kan/om han vill/om hon kan" = INVITE (asking about activity)
- "säg till X att [message]" = REPLY (send exact message)
- "svara X [message]" = REPLY (send exact message)
- "be X om Y" = INVITE
- "kolla om X svarat" / "har X svarat" = CHECK_STATUS
- "avsluta" / "stäng" / "sluta" = EXIT

För INVITE: förstå aktiviteten och tiden, generera inte meddelande.
För REPLY: extrahera EXAKT vad användaren vill säga, ändra inte orden.

Exempel:
- "säg till gustav om han kan ta kaffe imorgon" -> INVITE, event=kaffe, time=imorgon
- "säg till gustav strålande vi ses" -> REPLY, message="strålande vi ses"
- "svara anna det funkar perfekt" -> REPLY, message="det funkar perfekt"
- "fråga erik om lunch på fredag" -> INVITE, event=lunch, time=fredag
"""

    response = claude.messages.create(
        model=MODEL,
        max_tokens=500,
        messages=[{"role": "user", "content": prompt}]
    )

    raw = strip_markdown_codeblock(response.content[0].text)
    return json.loads(raw)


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

# Seio

Voice-first AI that acts on your behalf. Speak a command, it texts your contacts in your tone.

## How it works

- Record voice command
- Whisper + Deepgram transcribe speech
- Claude parses intent — recipient, action, time
- Generates message in your tone
- Sends SMS via Twilio
- Reads replies back via ElevenLabs

## Stack

- Python, Flask, Railway
- Whisper, Deepgram — speech-to-text
- Claude API — intent parsing
- ElevenLabs — voice output
- Twilio — SMS

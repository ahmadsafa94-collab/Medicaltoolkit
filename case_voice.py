"""
Voice for patient cases, a private trial for the admin (owner, 22 Dec 2026: natural voice, in turns, English only, "for
now let it be available for the admin only").

The student's recording becomes text (they check it before it is sent) and the patient's lines are read aloud. Both by
Google Cloud, with one API key: GOOGLE_SPEECH_KEY (Railway), a key limited to the Cloud Speech-to-Text and Cloud
Text-to-Speech APIs. Without it the case screen tells the admin what is missing. Findings and test results are never
voiced: they read better, and it keeps the cost down.

Recordings aren't kept. A spoken line is kept in memory for a while, so hearing it again costs nothing.
"""

import base64
import logging
import os
import re
import threading
from collections import OrderedDict

import httpx

import cost_ledger

logger = logging.getLogger(__name__)

LISTEN_URL = "https://speech.googleapis.com/v1/speech:recognize"
SPEAK_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
# List prices, for the cost numbers (Google gives the first 60 minutes and the first million characters a month free).
LISTEN_USD_PER_MINUTE = 0.024
SPEAK_USD_PER_MILLION_CHARS = 30.0

SAMPLE_RATE = 16_000                 # voice.js sends 16-bit mono WAV at this rate
MAX_SECONDS = 40
MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * MAX_SECONDS + 1000
MIN_SECONDS = 0.4
MAX_SPOKEN_CHARS = 700
_WAV_HEADER = 44

# (child or young, adult, older): Google's voices with a matching sound
VOICES = {"female": ("Leda", "Kore", "Gacrux"), "male": ("Puck", "Charon", "Algenib")}
# Words a history is full of and a general recogniser mishears. Nothing from the case itself: it could hint at it.
HINTS = ["shortness of breath", "chest pain", "palpitations", "haemoptysis", "melaena", "dysuria", "past medical history",
         "family history", "allergies", "vital signs", "ECG", "troponin", "CBC", "CRP", "ESR", "ABG", "D-dimer", "LFTs", "U&E",
         "lipase", "amylase", "urinalysis", "chest X-ray", "CT scan", "MRI", "ultrasound", "auscultate", "palpate", "percuss"]

_lock = threading.Lock()
_spoken: OrderedDict = OrderedDict()       # (voice, text) -> MP3 bytes
_MAX_SPOKEN = 60
_cost: dict[str, float] = {}               # case id -> USD since the last restart, shown on the case screen


class VoiceError(Exception):
    """Shown to the user as it is."""


def _key() -> str:
    return (os.environ.get("GOOGLE_SPEECH_KEY") or "").strip()


def state(is_admin: bool) -> str | None:
    """What the app is told: None (not for this user), "setup" (the key is missing) or "on"."""
    if not is_admin:
        return None
    return "on" if _key() else "setup"


def voice_for(patient: dict) -> str:
    sex = "female" if str(patient.get("sex") or "").strip().lower().startswith("f") else "male"
    age_text = str(patient.get("age") or "").lower()
    number = re.search(r"\d+", age_text)
    age = int(number.group()) if number else 40
    if number and re.search(r"month|week|day", age_text) and "year" not in age_text:
        age = 0
    return VOICES[sex][0 if age < 25 else 1 if age < 60 else 2]


def _call(url: str, body: dict, what: str) -> dict:
    if not _key():
        raise VoiceError("Voice isn't set up yet: GOOGLE_SPEECH_KEY is missing.")
    try:
        r = httpx.post(url, json=body, headers={"X-Goog-Api-Key": _key()}, timeout=30)
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("voice: %s failed (%s)", what, type(e).__name__)
        raise VoiceError("The voice service didn't answer. Try again, or type instead.")
    if r.status_code != 200 or not isinstance(data, dict):
        problem = data.get("error") if isinstance(data, dict) else None
        reason = str((problem or {}).get("message") or "")[:300] if isinstance(problem, dict) else ""
        logger.error("voice: %s refused (HTTP %s): %s", what, r.status_code, reason)
        # Only the admin sees this during the trial, so it says why (usually the API isn't switched on, or the key).
        raise VoiceError(f"The voice service refused (HTTP {r.status_code}). {reason}".strip())
    return data


def _charge(user_id: int, case_id: str, feature: str, usd: float) -> None:
    cost_ledger.record_speech(feature, usd, user_id)
    with _lock:
        _cost[case_id] = _cost.get(case_id, 0.0) + usd


def cost(case_id: str) -> float:
    with _lock:
        return round(_cost.get(case_id, 0.0), 4)


def listen(user_id: int, case_id: str, wav: bytes) -> str:
    """Blocking. A recording (16-bit mono WAV, SAMPLE_RATE) -> the words."""
    if (len(wav) <= _WAV_HEADER or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE" or wav[20:24] != b"\x01\x00\x01\x00"
            or int.from_bytes(wav[24:28], "little") != SAMPLE_RATE or int.from_bytes(wav[34:36], "little") != 16
            or wav[36:40] != b"data"):
        raise VoiceError("That recording couldn't be read. Try again, or type instead.")
    sound = wav[_WAV_HEADER:]
    seconds = len(sound) / 2 / SAMPLE_RATE
    if seconds < MIN_SECONDS:
        raise VoiceError("That was too short. Press the microphone, speak, then press it again.")
    if len(wav) > MAX_AUDIO_BYTES:
        raise VoiceError(f"Keep each recording under {MAX_SECONDS} seconds.")
    data = _call(LISTEN_URL, {
        "config": {"encoding": "LINEAR16", "sampleRateHertz": SAMPLE_RATE, "languageCode": "en-US", "model": "latest_long",
                   "enableAutomaticPunctuation": True, "speechContexts": [{"phrases": HINTS}]},
        "audio": {"content": base64.b64encode(sound).decode()},
    }, "listening")
    _charge(user_id, case_id, "case_voice_listen", seconds / 60 * LISTEN_USD_PER_MINUTE)
    parts = []
    for result in data.get("results") or []:
        options = result.get("alternatives") or []
        if options and options[0].get("transcript"):
            parts.append(options[0]["transcript"].strip())
    text = re.sub(r"\s+", " ", " ".join(parts)).strip()
    if not text:
        raise VoiceError("I couldn't hear any words. Try again, a little closer to the microphone.")
    return text


def speak(user_id: int, case: dict, index: int) -> bytes:
    """Blocking. MP3 of the patient's opening words (index 0) or of message index-1, if the patient said it."""
    messages = case["messages"]
    if index == 0:
        text = case["hidden"]["opening"]
    elif 0 < index <= len(messages) and messages[index - 1]["role"] == "patient":
        text = messages[index - 1]["text"]
    else:
        raise VoiceError("Only the patient's own words are read aloud.")
    text = re.sub(r"[*_#`]+", "", text).strip()          # any markdown would be read out
    if len(text) > MAX_SPOKEN_CHARS:
        text = text[:MAX_SPOKEN_CHARS].rsplit(" ", 1)[0]
    voice = voice_for(case["hidden"]["patient"])
    with _lock:
        if (voice, text) in _spoken:
            _spoken.move_to_end((voice, text))
            return _spoken[(voice, text)]
    data = _call(SPEAK_URL, {
        "input": {"text": text}, "voice": {"languageCode": "en-US", "name": f"en-US-Chirp3-HD-{voice}"},
        "audioConfig": {"audioEncoding": "MP3"},
    }, "speaking")
    try:
        sound = base64.b64decode(data.get("audioContent") or "")
    except (ValueError, TypeError):
        sound = b""
    if not sound:
        raise VoiceError("The voice service sent no sound. The answer is in the text.")
    _charge(user_id, case["id"], "case_voice_speak", len(text) / 1_000_000 * SPEAK_USD_PER_MILLION_CHARS)
    with _lock:
        _spoken[(voice, text)] = sound
        while len(_spoken) > _MAX_SPOKEN:
            _spoken.popitem(last=False)
    return sound

"""The consent check for calls, texts and WhatsApp messages.

One gate, in code, that every call and every message has to pass. It answers a
single question, "may we contact this number, on this channel, right now?",
and it answers no unless all of these hold:

1. The number is a real phone number.
2. The person has not opted out of email, and the number is not on the
   do-not-contact list (someone replied STOP, or you added it).
3. There is a stored yes for that channel: who agreed, when, and how. A yes
   to texts is not a yes to calls or to WhatsApp, or the other way round. No
   stored yes means no first message, ever.
4. It is not quiet hours where the person is (21:00 to 08:00 by default).

Nothing in Sellbird can skip it: ``sellbird.texting`` sends only what
``check`` allowed, at the moment of sending, and there is no flag that turns
the gate off. A text that fails the check is held with the reason, not sent.

A yes is evidence, so it is kept as a record and never edited: a later no is
a new row, and the newest row for a number and channel is the answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timezone

import pytz

MESSAGE_CHANNELS = ("sms", "whatsapp")     # the ones Sellbird sends on
CHANNELS = (*MESSAGE_CHANNELS, "call")
_NOUNS = {"sms": "text", "whatsapp": "WhatsApp message", "call": "call"}
# How a yes was given. Free text is accepted; these are the common ones.
SOURCES = ("form", "booking_page", "verbal", "written", "inbound_text", "import", "other")

# What a person texts to stop, in any case. Alone (or with only FILLER) it is
# an opt-out.
STOP_WORDS = ("stop", "stopall", "unsubscribe", "cancel", "end", "quit", "optout", "revoke")
FILLER = ("please", "pls", "plz", "now", "all", "thanks", "thank", "you", "it", "this")
CLEAR, AMBIGUOUS = "clear", "ambiguous"       # what opt_out_reading answers, else ""

# CLEAR needs the whole message to be one plain request to stop, apart from
# these. Any other word (a time, another thing, what to do instead) and it
# isn't one.
_AROUND = frozenset((
    "please pls plz thanks sir madam ji bhai mujhe hume humein isko ise ye yeh "
    "कृपया प्लीज प्लीज़ जी भाई सर मुझे इसे ये यह").split())
_EN_WAY = r"(?:texts?|texting|messages?|messaging|msgs?|sms|whatsapp|calls?|calling|contact(?:ing)?)"
_HI_WAY = r"(?:whatsapp |phone |text )?(?:message|msg|sms|whatsapp|call|phone|contact|text)"
_DV_WAY = r"(?:मैसेज|मेसेज|संदेश|कॉल|फोन|फ़ोन|संपर्क|व्हाट्सएप)"
_PLAIN = re.compile(
    # "stop texting me", "don't call me", "remove my number"
    rf"(?:why dont you )?(?:stop(?: sending)?(?: me| us)?(?: all| these| this| any| more| the| your)*"
    rf"(?: {_EN_WAY})?|(?:dont|do not|never) (?:ever )?(?:send (?:me |us )?(?:any )?(?:more )?)?{_EN_WAY}"
    r"|(?:remove|delete|lose) (?:my|this) number|(?:remove|unsubscribe)(?: me| us)?(?: from (?:your|the|this) list)?"
    r"|take me off(?: your| the| this)?(?: list)?|opt me out|leave (?:me|us) alone)"
    r"(?: me| us)?(?: again| anymore| any more| on this number)*"
    # "message karna band karo"
    rf"|(?:{_HI_WAY} )?(?:(?:karna|bhejna) )?(?:mat|mt|band|bandh) "
    r"(?:karo|karna|kro|karen|karein|kare|kijiye|kar do|kr do|kardo|kar dijiye|bhejo|bhejna|bhejiye|bhejen)"
    # "मैसेज भेजना बंद करो"
    rf"|(?:{_DV_WAY} )?(?:(?:करना|भेजना) )?(?:मत|बंद|बन्द) "
    r"(?:करो|करें|करना|कर दो|कर दें|कीजिए|कीजिये|करिए|करिये|भेजो|भेजें|भेजिए|भेजिये|भेजना)")

# Anything short of that which may be asking us to stop: a stop word, or a no
# beside a word for contact. A person reads it, so this errs towards holding.
_STOPPING = frozenset(STOP_WORDS + tuple(
    "stopped remove delete alone opt mat mt nahi nahin nhi band bandh मत नहीं नही बंद बन्द".split()))
_NO = frozenset("dont not no never na cant cannot wont".split())
_CONTACT = tuple("text messag msg sms whatsapp call phon contact send mail email number bhej sampark "
                 "मैसेज मेसेज संदेश कॉल फोन फ़ोन संपर्क भेज".split())
DEFAULT_QUIET_START = time(21, 0)
DEFAULT_QUIET_END = time(8, 0)

# Reasons, as codes a caller can act on and a sentence a person can read.
NO_NUMBER = "no_number"
OPTED_OUT = "opted_out"
DO_NOT_CONTACT = "do_not_contact"
NO_CONSENT = "no_consent"
QUIET_HOURS = "quiet_hours"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str = ""
    reason: str = ""
    retry: bool = False     # True when waiting fixes it (quiet hours)

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "code": self.code, "reason": self.reason, "retry": self.retry}


ALLOWED = Decision(True)


def normalise_phone(value, default_country: str = "1") -> str:
    """A number in E.164 form ("+13035550119"), or '' when it isn't one.

    A number without a country code is read as ``default_country``'s. Twilio's
    "whatsapp:" prefix is dropped first."""
    raw = re.sub(r"^whatsapp:", "", str(value or "").strip(), flags=re.IGNORECASE).strip()
    if not raw:
        return ""
    plus = raw.startswith("+")
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("00") and not plus:
        digits, plus = digits[2:], True
    if not plus:
        cc = re.sub(r"\D", "", str(default_country or "1"))
        if cc == "1" and len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        if cc == "1" and len(digits) != 10:
            return ""
        if cc == "91" and len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]     # "919876543210": the country code without its +
        digits = cc + digits.lstrip("0") if cc != "1" else cc + digits
    if digits.startswith("91"):
        # Indian numbers are always ten digits, with or without a trunk 0
        # ("+91 (0) 98765 43210"). Anything else is a fragment.
        national = digits[2:].lstrip("0")
        if len(national) != 10:
            return ""
        digits = "91" + national
    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        return ""
    return "+" + digits


def _words(text: str) -> list[str]:
    """Lower-case words, Hindi's vowel signs kept and "don't" read as "dont"."""
    said = re.sub("['\u2018\u2019]", "", str(text or "").lower())
    said = re.sub(r"\bopt[\s-]+out\b", "optout", said)
    return re.findall(r"[\w\u0900-\u0963\u0971-\u097f]+", said)


def is_stop(text: str) -> bool:
    """Is this inbound text a bare stop word? "STOP", "Stop.", "stop please"."""
    words = _words(text)
    return any(w in STOP_WORDS for w in words) and all(w in STOP_WORDS or w in FILLER for w in words)


def opt_out_reading(text: str) -> str:
    """Is this inbound text an opt-out? Decided in code, so it works when the
    model can't be used.

    CLEAR, which is permanent: unmistakably just an opt-out. A bare stop word,
    one plain request to stop ("lose my number", "message mat karo"), or a
    reply the email Handler's rules read as nothing else ("no thanks"). Never
    with a question mark.
    AMBIGUOUS: anything else that may be asking us to stop, so a person has to
    look. Else ""."""
    from sellbird.agents.handler import _opt_out_reason
    said = str(text or "")
    words = _words(said)
    rest = [w for w in _words(re.sub(r"(?i)\bthank you\b", " ", said)) if w not in _AROUND]
    email = _opt_out_reason(said, said)
    if "?" not in said and (is_stop(said) or _PLAIN.fullmatch(" ".join(rest)) or (
            email and (email["rule"] == "only_words" or set(rest) <= set(_words(email["matched"]))))):
        return CLEAR
    found = set(words)
    if (email or found & _STOPPING or {"lose", "number"} <= found
            or (found & _NO and any(w.startswith(_CONTACT) for w in words))):
        return AMBIGUOUS
    return ""


def _clock(value, fallback: time) -> time:
    try:
        return time.fromisoformat(str(value))
    except (TypeError, ValueError):
        return fallback


def quiet_window(config) -> tuple[time, time]:
    quiet = getattr(getattr(config, "texting", None), "quiet_hours", None)
    return (_clock(getattr(quiet, "start", None), DEFAULT_QUIET_START),
            _clock(getattr(quiet, "end", None), DEFAULT_QUIET_END))


def in_quiet_hours(config, now: datetime, zone: str) -> bool:
    """Is ``now`` (UTC, aware or naive) inside quiet hours on the clock of ``zone``?"""
    start, end = quiet_window(config)
    if start == end:
        return False
    try:
        tz = pytz.timezone(zone or "UTC")
    except pytz.UnknownTimeZoneError:
        tz = pytz.UTC
    aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    local = aware.astimezone(tz).time()
    if start < end:
        return start <= local < end
    return local >= start or local < end      # the usual case: over midnight


async def check(state, config, *, channel: str, phone: str, prospect_id: str = "",
                now: datetime | None = None) -> Decision:
    """May we contact ``phone`` on ``channel`` right now? See the module docstring.

    ``state`` is a StateManager. The answer is never cached: a STOP that
    arrived a second ago counts."""
    from sellbird.config import operator_timezone
    if channel not in CHANNELS:
        return Decision(False, "bad_channel", f"{channel!r} is not a channel Detective Leads knows")
    country = getattr(getattr(config, "texting", None), "default_country_code", "1")
    number = normalise_phone(phone, country)
    if not number:
        return Decision(False, NO_NUMBER, "there is no valid phone number for them")

    zone = ""
    if prospect_id:
        person = await state.get_prospect(prospect_id)
        if person is not None:
            if person.status == "opted_out":
                return Decision(False, OPTED_OUT, "they opted out, so nothing more goes to them on any channel")
            zone = person.timezone or ""
    blocked = await state.phone_blocked(number)
    if blocked:
        why = "they replied STOP" if blocked == "opted_out" else "the number is on your do-not-contact list"
        return Decision(False, DO_NOT_CONTACT, why)

    consent = await state.current_consent(number, channel)
    if consent is None or consent["status"] != "granted":
        what = _NOUNS[channel]
        if consent is None:
            return Decision(False, NO_CONSENT, f"there is no stored yes to {what}s from this number, "
                                               f"and Detective Leads never sends a first {what} without one")
        return Decision(False, NO_CONSENT, f"they took back their yes to {what}s")

    moment = now or datetime.now(timezone.utc)
    if in_quiet_hours(config, moment, zone or operator_timezone(config)):
        start, end = quiet_window(config)
        return Decision(False, QUIET_HOURS,
                        f"it is quiet hours for them ({start:%H:%M} to {end:%H:%M}); it waits until then",
                        retry=True)
    return ALLOWED

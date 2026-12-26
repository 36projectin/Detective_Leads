"""Texts and WhatsApp messages through your own Twilio account.

Sellbird registers no numbers of its own: you connect the Twilio account that
already carries your number and its carrier registration (A2P 10DLC in the
US), and messages go out as you. The values in ``.env``:

    TWILIO_ACCOUNT_SID=AC...
    TWILIO_AUTH_TOKEN=...
    TWILIO_FROM_NUMBER=+13035550100        # or TWILIO_MESSAGING_SERVICE_SID=MG...
    TWILIO_WHATSAPP_NUMBER=+13035550100    # your WhatsApp sender, if you use one

Either channel works without the other. WhatsApp is the same API with
"whatsapp:" in front of both numbers. Only two calls are made: send one
message, and list messages that arrived. Inbound messages are *polled*, not
pushed, so nothing has to be reachable from the internet: a locally running
Sellbird reads them the same way it reads a mailbox. Whether a message may be
sent at all is not decided here; see ``sellbird.consent`` and
``sellbird.texting``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

API = "https://api.twilio.com/2010-04-01"
TIMEOUT_SECONDS = 15.0
WHATSAPP = "whatsapp:"


class TwilioError(Exception):
    """Twilio refused, or could not be reached. The message is safe to show."""


def _bare(number: str) -> str:
    """A number without the "whatsapp:" in front."""
    number = str(number or "").strip()
    return number[len(WHATSAPP):].strip() if number.lower().startswith(WHATSAPP) else number


class TwilioClient:
    def __init__(self, account_sid: str, auth_token: str, *, from_number: str = "",
                 messaging_service_sid: str = "", whatsapp_number: str = "", http=None):
        self.account_sid = account_sid
        self._auth = (account_sid, auth_token)
        self.from_number = from_number
        self.messaging_service_sid = messaging_service_sid
        self.whatsapp_number = _bare(whatsapp_number)
        self._http = http

    @classmethod
    def from_env(cls, env=os.environ, http=None) -> "TwilioClient | None":
        """A client from the environment, or None when neither channel is connected."""
        if connection_problem(env, "sms") and connection_problem(env, "whatsapp"):
            return None
        return cls(env["TWILIO_ACCOUNT_SID"].strip(), env["TWILIO_AUTH_TOKEN"].strip(),
                   from_number=env.get("TWILIO_FROM_NUMBER", "").strip(),
                   messaging_service_sid=env.get("TWILIO_MESSAGING_SERVICE_SID", "").strip(),
                   whatsapp_number=env.get("TWILIO_WHATSAPP_NUMBER", "").strip(), http=http)

    def problem(self, channel: str) -> str:
        """Why this client can't use ``channel``, or '' when it can."""
        if channel == "whatsapp":
            return "" if self.whatsapp_number else "set TWILIO_WHATSAPP_NUMBER in .env"
        if self.from_number or self.messaging_service_sid:
            return ""
        return "set TWILIO_FROM_NUMBER or TWILIO_MESSAGING_SERVICE_SID in .env"

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        import httpx
        url = f"{API}/Accounts/{self.account_sid}/{path}"
        try:
            if self._http is not None:
                response = await self._http.request(method, url, auth=self._auth, **kwargs)
            else:
                async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                    response = await client.request(method, url, auth=self._auth, **kwargs)
        except Exception as e:
            raise TwilioError(f"Twilio could not be reached ({type(e).__name__})")
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            detail = str(data.get("message") or "").strip() if isinstance(data, dict) else ""
            raise TwilioError(f"Twilio answered {response.status_code}" + (f": {detail}" if detail else ""))
        return data if isinstance(data, dict) else {}

    async def send(self, to: str, body: str = "", *, channel: str = "sms", content_sid: str = "",
                   variables: dict | None = None) -> dict:
        """Send one message. Returns {"sid", "status"}.

        ``content_sid`` sends an approved WhatsApp template, filled with
        ``variables`` ({"1": ...}); Twilio takes no Body with it."""
        if self.problem(channel):
            raise TwilioError(self.problem(channel))
        if channel == "whatsapp":
            form = {"To": WHATSAPP + to, "From": WHATSAPP + self.whatsapp_number}
        elif self.messaging_service_sid:
            form = {"To": to, "MessagingServiceSid": self.messaging_service_sid}
        else:
            form = {"To": to, "From": self.from_number}
        if content_sid:
            form["ContentSid"] = content_sid
            if variables:
                form["ContentVariables"] = json.dumps(variables)
        else:
            form["Body"] = body
        data = await self._request("POST", "Messages.json", data=form)
        return {"sid": str(data.get("sid") or ""), "status": str(data.get("status") or "queued")}

    async def inbound_since(self, since: datetime | None = None, limit: int = 50,
                            channel: str = "sms") -> list[dict]:
        """Messages people sent to your number on ``channel``, oldest first:
        {"sid", "from", "body", "at", "channel"}.

        Each is tagged by its own prefix: with a messaging service and no
        number, the "sms" query returns WhatsApp messages too."""
        params = {"PageSize": str(limit)}
        if channel == "whatsapp":
            params["To"] = WHATSAPP + self.whatsapp_number
        elif self.from_number:
            params["To"] = self.from_number
        if since is not None:
            params["DateSent>"] = since.strftime("%Y-%m-%d")
        data = await self._request("GET", "Messages.json", params=params)
        out = []
        for m in data.get("messages") or []:
            if not str(m.get("direction") or "").startswith("inbound"):
                continue
            try:
                at = parsedate_to_datetime(m.get("date_sent") or m.get("date_created") or "")
                at = at.astimezone(timezone.utc).replace(tzinfo=None)
            except (TypeError, ValueError):
                at = datetime.now(timezone.utc).replace(tzinfo=None)
            sender = str(m.get("from") or "")
            out.append({"sid": str(m.get("sid") or ""), "from": _bare(sender),
                        "channel": "whatsapp" if sender.lower().startswith(WHATSAPP) else "sms",
                        "body": str(m.get("body") or ""), "at": at.isoformat()})
        return sorted(out, key=lambda m: m["at"])


def connection_problem(env=os.environ, channel: str = "sms") -> str:
    """Why Twilio can't be used on ``channel`` yet, or '' when it is connected."""
    missing = [k for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN") if not env.get(k, "").strip()]
    if missing:
        return "not set in .env: " + ", ".join(missing)
    if not env.get("TWILIO_ACCOUNT_SID", "").strip().startswith("AC"):
        return "TWILIO_ACCOUNT_SID should start with AC"
    if channel == "whatsapp":
        number = _bare(env.get("TWILIO_WHATSAPP_NUMBER", ""))
        if not number:
            return "set TWILIO_WHATSAPP_NUMBER (your WhatsApp sender) in .env"
        if not number.startswith("+"):
            return "TWILIO_WHATSAPP_NUMBER should start with + and the country code"
        return ""
    if not (env.get("TWILIO_FROM_NUMBER", "").strip() or env.get("TWILIO_MESSAGING_SERVICE_SID", "").strip()):
        return "set TWILIO_FROM_NUMBER (your number) or TWILIO_MESSAGING_SERVICE_SID in .env"
    return ""

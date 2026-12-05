"""mail.tm inboxes for one job; mailbox credentials stay in memory."""
import asyncio
import re
import secrets
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from .crypto import b64url_decode

MAIL_API = "https://api.mail.tm"
DOMAIN_PATTERN = re.compile(r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
MESSAGE_ID_PATTERN = re.compile(r"^[a-fA-F0-9]{24}$")
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9._~\-]{1,4096}$")
CONFIRM_PATTERN = re.compile(r"^/?(?:#)?confirm/?([A-Za-z0-9_-]{20,})$", re.I)
MEGA_HOSTS = {"mega.nz", "mega.co.nz", "mega.io"}
URL_PATTERN = re.compile(r"https://[^\s<>\"']+", re.I)


class TemporaryMailError(Exception):
    pass


@dataclass(repr=False)
class Inbox:
    email: str
    token: str = field(repr=False)
    account_id: str = field(repr=False)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.links.extend(value for key, value in attrs if key.lower() == "href" and value)


def _confirmation_code(url):
    try:
        parsed = urlsplit(url.strip())
        if (parsed.scheme.lower() != "https" or parsed.hostname not in MEGA_HOSTS
                or parsed.username or parsed.password or parsed.port not in (None, 443)
                or parsed.query or (parsed.path not in ("", "/") and parsed.fragment)):
            return None
        part = parsed.fragment if parsed.fragment else parsed.path
        match = CONFIRM_PATTERN.fullmatch(part)
        if not match:
            return None
        code = b64url_decode(match.group(1))
        return match.group(1) if code.startswith(b"ConfirmCodeV2") else None
    except (ValueError, TypeError):
        return None


def find_confirmation(message):
    if not isinstance(message, dict):
        raise TemporaryMailError("Invalid message response")
    html = message.get("html") or []
    if isinstance(html, str):
        html = [html]
    if not isinstance(html, list):
        raise TemporaryMailError("Invalid message response")
    links = []
    for fragment in html:
        if not isinstance(fragment, str) or len(fragment) > 1_000_000:
            continue
        parser = _Links()
        try:
            parser.feed(fragment)
        except (ValueError, TypeError):
            continue
        links.extend(parser.links)
    plain = message.get("text") or ""
    if isinstance(plain, str) and len(plain) <= 1_000_000:
        links.extend(hit.rstrip(".,)") for hit in URL_PATTERN.findall(plain))
    for link in links:
        code = _confirmation_code(link)
        if code:
            return code
    return None


def _members(data):
    if not isinstance(data, dict):
        raise TemporaryMailError("Invalid mail.tm response")
    items = data.get("hydra:member", data.get("member"))
    if not isinstance(items, list):
        raise TemporaryMailError("Invalid mail.tm response")
    return items


async def create_inbox(http):
    try:
        response = await http.get(f"{MAIL_API}/domains", timeout=15, follow_redirects=False)
        response.raise_for_status()
        domains = _members(response.json())
        available = [d["domain"] for d in domains if isinstance(d, dict) and d.get("isActive") is True
                     and d.get("isPrivate") is False and isinstance(d.get("domain"), str)
                     and DOMAIN_PATTERN.fullmatch(d["domain"])]
        if not available:
            raise TemporaryMailError("No active mail.tm domain")
        email = f"{secrets.token_hex(12)}@{available[0].lower()}"
        mailbox_password = secrets.token_urlsafe(24)
        response = await http.post(
            f"{MAIL_API}/accounts", json={"address": email, "password": mailbox_password},
            timeout=15, follow_redirects=False,
        )
        response.raise_for_status()
        account = response.json()
        account_id = account.get("id") if isinstance(account, dict) else None
        if not isinstance(account_id, str) or not MESSAGE_ID_PATTERN.fullmatch(account_id):
            raise TemporaryMailError("Invalid mail.tm account response")
        response = await http.post(
            f"{MAIL_API}/token", json={"address": email, "password": mailbox_password},
            timeout=15, follow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
        token = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
            raise TemporaryMailError("Invalid mail.tm token response")
        return Inbox(email=email, token=token, account_id=account_id)
    except (httpx.HTTPError, ValueError) as exc:
        raise TemporaryMailError("mail.tm inbox could not be created") from exc


async def wait_for_confirmation(http, inbox, *, attempts=18, interval=10, cancelled=None):
    """Poll only for mail arrival; HTTP failures stop the job immediately."""
    headers = {"Authorization": f"Bearer {inbox.token}"}
    seen = set()
    for attempt in range(attempts):
        if cancelled and cancelled.is_set():
            raise asyncio.CancelledError
        try:
            response = await http.get(
                f"{MAIL_API}/messages", headers=headers, timeout=15, follow_redirects=False,
            )
            response.raise_for_status()
            for summary in _members(response.json()):
                msg_id = summary.get("id") if isinstance(summary, dict) else None
                if not isinstance(msg_id, str) or not MESSAGE_ID_PATTERN.fullmatch(msg_id) or msg_id in seen:
                    continue
                if len(seen) >= 5:
                    raise TemporaryMailError("Too many unrelated inbox messages")
                seen.add(msg_id)
                message = await http.get(
                    f"{MAIL_API}/messages/{msg_id}", headers=headers, timeout=15, follow_redirects=False,
                )
                message.raise_for_status()
                code = find_confirmation(message.json())
                if code:
                    return code
        except (httpx.HTTPError, ValueError) as exc:
            raise TemporaryMailError("mail.tm inbox could not be read") from exc
        if attempt + 1 < attempts:
            if cancelled:
                try:
                    await asyncio.wait_for(cancelled.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass
                else:
                    raise asyncio.CancelledError
            else:
                await asyncio.sleep(interval)
    raise TemporaryMailError("MEGA verification email did not arrive in time")

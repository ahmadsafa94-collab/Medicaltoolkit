"""
Buying a plan on medicaltoolkit.app and inside @Medicaltoolkit_bot (owner, 23 Dec 2026): the page is site/checkout.html,
this is what its /api/checkout/... calls do.

No money is handled here. The Medic Accounts shop prices the order, gives the payment details, takes the receipt, checks it
(automatically when it matches, else by the admin in Medic SalesBot) and then puts the plan on the account through
/api/shop/account... This server only passes the page's calls on, with the key the two servers already share (SHOP_API_KEY,
sent as X-Shop-Key; the shop's side is telegram-order-bot toolkit_checkout.py). Only the fields listed in _FIELDS are passed
on; the visitor's network address goes as a keyed hash. Passwords and order tokens are never logged or kept.
"""
import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import time

import httpx

import panel_link
import signup

logger = logging.getLogger(__name__)

RECEIPT_MAX_BODY = 29 * 1024 * 1024
OPTIONS_TTL = 20            # seconds: a price or method changed in the panel shows here at once
UNREACHABLE = "The payment service can't be reached right now. Please try again in a minute."
TOO_MANY = "Too many tries. Please wait a while and try again."

_FIELDS = {
    "order": ("item", "payment_method", "email", "account"),
    "status": ("order_id", "token"),
    "method": ("order_id", "token", "payment_method"),
    "receipt": ("order_id", "token", "payer_name", "receipts"),
    "details": ("order_id", "token", "fulfilment_id", "fields", "account_type"),
    "cancel": ("order_id", "token"),
}
# name -> (calls, seconds) per network. "order" also answers whether a username exists: kept low.
_LIMITS = {"order": (40, 3600), "status": (600, 3600), "method": (120, 3600), "receipt": (30, 3600),
           "details": (30, 3600), "cancel": (30, 3600)}
ACTIONS = tuple(_FIELDS)

RECEIPTS_AT_ONCE, RECEIPTS_AT_ONCE_PER_NET = 6, 2   # uploads being read or passed on; more are refused before their body is read
RECEIPT_READ_SECONDS = 180                          # a slow upload can't keep its place for ever
_uploading: dict = {}
_options = {"at": 0.0, "data": None}


class CheckoutError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _key() -> str:
    return os.environ.get("SHOP_API_KEY", "").strip()


def _net(ip: str) -> str:
    return hmac.new(_key().encode(), str(ip or "?").encode(), hashlib.sha256).hexdigest()[:32]


async def _call(name: str, body: dict | None = None, timeout: float = 25) -> dict:
    if not _key():
        raise CheckoutError(404, "Buying here isn't available right now.")
    url = f"{panel_link.shop_url()}/api/toolkit_site/{name}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            headers = {"X-Shop-Key": _key()}
            r = await (http.get(url, headers=headers) if body is None else http.post(url, json=body, headers=headers))
    except httpx.HTTPError as e:
        logger.warning("checkout: %s failed (%s)", name, type(e).__name__)
        raise CheckoutError(502, UNREACHABLE)
    try:
        data = r.json()
    except ValueError:
        data = None
    if r.status_code == 200 and isinstance(data, dict) and data.pop("ok", False):
        return data
    error = data.get("error") if isinstance(data, dict) else None
    if r.status_code in (400, 404, 409, 413, 429) and isinstance(error, str) and error:
        # the shop's own form has a New Account choice; this page has none
        raise CheckoutError(r.status_code, error.replace("Check it, or choose New Account.", "Please check it.")[:400])
    if r.status_code == 404:     # the sale is off in the shop
        raise CheckoutError(404, "Buying here isn't available right now.")
    logger.warning("checkout: %s answered %s", name, r.status_code)
    raise CheckoutError(502, UNREACHABLE)


async def options() -> dict:
    if not _options["data"] or time.time() - _options["at"] > OPTIONS_TTL:
        _options.update(data=await _call("options"), at=time.time())
    return _options["data"]


async def purchases(units: list) -> dict:
    """{(order_id, unit): {title, total, method, bought_at}} for units of the Toolkit's own orders the shop still knows."""
    data = await _call("purchases", {"units": [list(u) for u in units[:200]]}, timeout=10)
    out = {}
    for p in data.get("purchases") or []:
        if isinstance(p, dict):
            out[(p.get("order_id"), p.get("unit"))] = {k: p.get(k) for k in ("title", "total", "method", "bought_at")}
    return out


@contextlib.contextmanager
def receipt_slot(ip: str):
    if sum(_uploading.values()) >= RECEIPTS_AT_ONCE or _uploading.get(ip, 0) >= RECEIPTS_AT_ONCE_PER_NET:
        raise CheckoutError(429, "Many receipts are being sent right now. Please try again in a minute.")
    _uploading[ip] = _uploading.get(ip, 0) + 1
    try:
        yield
    finally:
        _uploading[ip] -= 1
        if not _uploading[ip]:
            del _uploading[ip]


def allowed(name: str, ip: str) -> bool:
    limit, seconds = _LIMITS[name]
    return signup._allowed([(f"checkout:{name}:{ip}", limit, seconds)])


async def act(name: str, body: dict, ip: str, telegram_id: int | None = None) -> dict:
    payload = {k: body[k] for k in _FIELDS[name] if k in body}
    if name == "order":
        payload["ip"] = _net(ip)
        if telegram_id:
            payload["telegram_id"] = int(telegram_id)
    if name == "receipt":
        return await _call(name, payload, timeout=120)
    return await _call(name, payload)

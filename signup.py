"""
Free accounts on the website (owner, 22 Dec 2026): sign up or sign in with Google, or with a 6-digit code sent by email.
Nothing shows until the owner adds the keys (Railway variables):
  Google  GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET (redirect address: WEB_ORIGIN + /api/web/google/callback)
  email   RESEND_API_KEY (the same service the shop uses) and, if wanted, EMAIL_FROM

Both prove who owns the email address, and the address is what an account is found by:
  * no account with it: they choose a username and password (owner, 24 Dec 2026; choose_login), and only then is there a
    free account (accounts.create_free_login: access "free", so guest limits), and a guest's work moves in: their books, notes and cards, and what is left of their 3 free days (promos). No new trial comes with it.
  * an account that was made this way (also once it has a plan): signed in to it, and a guest's work joins it.
  * any other account with it is refused: its username and password are the way in. The email on a bought account was
    only typed at the shop, never proven, so its owner and the owner of the address may be two people.
  * an account the admin uses, or a disabled one: refused.
A plan is bought for the free account by its username (shop: Renewal, accounts.shop_renew) and keeps
everything in it. A new account can't be bought with its email: that would let anyone who types it in.

A third way: a username, password and email on the checkout page (password_account). With the email key set a code sent to
the address must be entered (owner, 24 Dec 2026), and the account is then like one made by a code. Without it the address is
not proven: it signs nobody in, and while that account is free it gives way to whoever proves the address or buys with it
(accounts.release_typed_email).

Codes and Google sign-ins in progress are kept in memory only (minutes; a restart means asking again). A code is stored as
a hash, works once, for 10 minutes and 5 tries, and only together with the random ticket its own browser was given.
"""

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import threading
import time
from urllib.parse import urlencode

import httpx

import accounts
import data_migration
import promos
import subscriptions

logger = logging.getLogger(__name__)

CODE_SECONDS = 600
CODE_TRIES = 5
GOOGLE_SECONDS = 600
CHOOSE_SECONDS = 1800
NEW_ACCOUNTS_PER_NETWORK = 5      # a day
PASSWORD_ACCOUNTS_PER_DAY = 500   # all networks together
PASSWORD_TRIES_PER_NETWORK = 30   # an hour
EMAIL_FROM_DEFAULT = "Medical Toolkit <login@mail.medicaccounts.app>"   # the domain the shop already sends from
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_COOKIE = "mtk_google"
GOOGLE_COOKIE_PATH = "/api/web/google"

_lock = threading.RLock()
_codes: dict[str, dict] = {}      # ticket -> {email, hash, until, tries}
_chosen: dict[str, dict] = {}     # ticket -> {email, how, until}: proven, a username and password still to be chosen
_google: dict[str, dict] = {}     # cookie value -> {state, nonce, verifier, until, email}
_hits: dict[str, list] = {}       # rate limits: key -> times
_MAX_PENDING = 5000


class SignupError(Exception):
    """Shown to the person. `code`: for the way back from Google, where the app has its own text for each."""

    def __init__(self, text: str, code: str = "failed"):
        super().__init__(text)
        self.code = code


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def origin() -> str:
    return (_env("WEB_ORIGIN") or "https://medicaltoolkit.app").rstrip("/")


def options() -> dict:
    """What the login screen offers."""
    return {"google": bool(_env("GOOGLE_CLIENT_ID") and _env("GOOGLE_CLIENT_SECRET")), "email": bool(_env("RESEND_API_KEY"))}


def _allowed(checks) -> bool:
    """checks: [(key, limit, seconds)]. Counts one use of each only when all have room."""
    now = time.time()
    with _lock:
        for key, limit, secs in checks:
            if sum(1 for t in _hits.get(key, ()) if t > now - secs) >= limit:
                return False
        if len(_hits) > 20000:
            for key in [k for k, v in _hits.items() if v[-1] < now - 86400]:
                _hits.pop(key, None)
        for key, _, secs in checks:
            _hits[key] = [t for t in _hits.get(key, ()) if t > now - secs] + [now]
    return True


def _full(key: str, limit: int) -> bool:
    """No room left today, without counting a use."""
    now = time.time()
    return sum(1 for t in _hits.get(key, ()) if t > now - 86400) >= limit


def _trim(table: dict) -> None:
    now = time.time()
    for key in [k for k, v in table.items() if v["until"] < now]:
        table.pop(key, None)
    while len(table) >= _MAX_PENDING:
        table.pop(next(iter(table)))


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------

def _hash(ticket: str, code: str) -> str:
    return hashlib.sha256(f"{ticket}:{code}".encode()).hexdigest()


def _send_code(email: str, code: str, reset: str = "") -> None:
    """reset: the username whose password is being changed."""
    if reset:
        text = (f"Your Medical Toolkit code is {code}\n\nEnter it to choose a new password. It works for 10 minutes.\n\n"
                f"Your username: {reset}\n\nIf you didn't ask for it, you can ignore this email: your password stays as it is.")
    else:
        text = (f"Your Medical Toolkit code is {code}\n\nIt works for 10 minutes. Enter it on medicaltoolkit.app to continue.\n\n"
                "If you didn't ask for it, you can ignore this email: nobody can get in without the code.")
    body = "".join(f"<p style=\"font:16px/1.5 sans-serif;color:#16283a\">{html.escape(p)}</p>" for p in text.split("\n\n")[1:])
    payload = {"from": _env("EMAIL_FROM") or EMAIL_FROM_DEFAULT, "to": [email], "subject": f"{code} is your code for a new password" if reset else f"{code} is your Medical Toolkit code",
               "text": text, "html": f"<p style=\"font:16px/1.5 sans-serif;color:#16283a\">Your Medical Toolkit code is</p>"
               f"<p style=\"font:700 32px/1.2 sans-serif;letter-spacing:6px;color:#16283a\">{code}</p>{body}"}
    try:
        r = httpx.post(_env("RESEND_API_URL") or "https://api.resend.com/emails", json=payload, timeout=20,
                       headers={"Authorization": f"Bearer {_env('RESEND_API_KEY')}"})
    except httpx.HTTPError as e:
        logger.warning("sign-up: code to %s not sent (%s)", promos._mask(email), type(e).__name__)
        raise SignupError("The email couldn't be sent. Please try again in a minute.")
    if r.status_code >= 300:
        logger.error("sign-up: code to %s refused by the email service (HTTP %s)", promos._mask(email), r.status_code)
        raise SignupError("The email couldn't be sent. Please check the address, or try again later.")


def email_start(raw_email, ip: str, reset: str = "") -> str:
    """Sends a code; returns the ticket the browser sends back with it. Says the same whether or not an account exists."""
    if not options()["email"]:
        raise SignupError("Signing in by email isn't available.")
    try:
        email = accounts.clean_email(raw_email)
    except accounts.AccountError as e:
        raise SignupError(str(e))
    if not email:
        raise SignupError("Enter your email address.")
    if not _allowed([(f"mail:{email}", 3, 3600), (f"mailday:{email}", 8, 86400), (f"mailnet:{promos._net_key(ip)}", 10, 3600),
                     ("mailall", 300, 3600)]):
        raise SignupError("Too many codes were asked for. Please try again in an hour.")
    ticket, code = secrets.token_urlsafe(24), f"{secrets.randbelow(10 ** 6):06d}"
    _send_code(email, code, *([reset] if reset else []))
    with _lock:
        _trim(_codes)
        _codes[ticket] = {"email": email, "hash": _hash(ticket, code), "until": time.time() + CODE_SECONDS, "tries": 0,
                          "reset": reset}
    return ticket


def email_check(ticket, code) -> str:
    """The email address this code proves. Raises SignupError."""
    return _check_code(ticket, code, False)["email"]


def reset_start(who, ip: str) -> dict:
    """Forgot password (owner, 24 Dec 2026): a code to the email address on the account, found by username or email.
    {ticket, email}, the address with most of it hidden. It says when there is no such account, as signing up does too."""
    if not options()["email"]:
        raise SignupError("A new password by email isn't available right now. Contact us and we'll help you.")
    if not _allowed([(f"newtry:{promos._net_key(ip)}", PASSWORD_TRIES_PER_NETWORK, 3600)]):
        raise SignupError("Too many tries. Please wait a while and try again.")
    name, email = accounts.account_for_reset(who)
    return {"ticket": email_start(email, ip, name), "email": promos._mask(email)}


def reset_finish(ticket, code, password) -> dict:
    """The code and a new password: {username}. Every device is signed out; the page then logs in with them."""
    accounts.check_new_password(password)                 # before the code is used up
    entry = _check_code(ticket, code, True)
    accounts.reset_own_password(entry["reset"], entry["email"], password)
    return {"username": entry["reset"]}


def _check_code(ticket, code, reset: bool) -> dict:
    """The entry of a right code, once. A code for a new password does nothing else, and the other way round."""
    ticket, code = str(ticket or ""), "".join(c for c in str(code or "") if c in "0123456789")
    with _lock:
        _trim(_codes)
        entry = _codes.get(ticket)
        if entry is None or bool(entry.get("reset")) != reset:
            raise SignupError("This code has expired. Ask for a new one.")
        entry["tries"] += 1
        if hmac.compare_digest(entry["hash"], _hash(ticket, code)):
            _codes.pop(ticket)
            return entry
        if entry["tries"] >= CODE_TRIES:
            _codes.pop(ticket)
            raise SignupError("Too many wrong codes. Ask for a new one.")
    raise SignupError("That code isn't right. Check the email and try again.")


# ---------------------------------------------------------------------------
# Google (OpenID Connect, code flow with PKCE; no Google script on the page)
# ---------------------------------------------------------------------------

def _redirect_uri() -> str:
    return origin() + "/api/web/google/callback"


def google_start(ip: str) -> tuple[str, str]:
    """(cookie value, Google's address to go to)."""
    if not options()["google"]:
        raise SignupError("Signing in with Google isn't available.")
    if not _allowed([(f"google:{promos._net_key(ip)}", 60, 3600)]):
        raise SignupError("Too many attempts. Please try again in an hour.")
    key, state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with _lock:
        _trim(_google)
        _google[key] = {"state": state, "nonce": nonce, "verifier": verifier, "until": time.time() + GOOGLE_SECONDS, "email": None}
    return key, GOOGLE_AUTH + "?" + urlencode({
        "client_id": _env("GOOGLE_CLIENT_ID"), "redirect_uri": _redirect_uri(), "response_type": "code", "scope": "openid email",
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})


def google_callback(key, state, code) -> None:
    """Google sent the person back: its answer is checked and the proven email kept for google_finish."""
    with _lock:
        _trim(_google)
        entry = _google.get(str(key or ""))
        # one try per sign-in: the state is used up here
        expected = entry.pop("state", None) if entry else None
    if not expected or not code or not hmac.compare_digest(expected.encode(), str(state or "").encode()):
        raise SignupError("The Google sign-in expired. Please try again.", "expired")
    try:
        r = httpx.post(_env("GOOGLE_TOKEN_URL") or GOOGLE_TOKEN, timeout=20, data={
            "code": str(code), "client_id": _env("GOOGLE_CLIENT_ID"), "client_secret": _env("GOOGLE_CLIENT_SECRET"),
            "redirect_uri": _redirect_uri(), "grant_type": "authorization_code", "code_verifier": entry["verifier"]})
        # The ID token comes straight from Google over HTTPS, so its signature needn't be checked again (OpenID Connect
        # Core 3.1.3.7); who it is for, from whom, its age and the nonce are.
        part = r.json()["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        logger.warning("sign-up: Google's answer couldn't be used (%s)", type(e).__name__)
        raise SignupError("Google couldn't confirm the sign-in. Please try again.")
    ok = (isinstance(claims, dict) and claims.get("aud") == _env("GOOGLE_CLIENT_ID")
          and claims.get("iss") in ("https://accounts.google.com", "accounts.google.com")
          and hmac.compare_digest(str(claims.get("nonce") or "").encode(), entry["nonce"].encode())
          and isinstance(claims.get("exp"), (int, float)) and claims["exp"] > time.time())
    if not ok:
        logger.warning("sign-up: Google's answer failed the checks")
        raise SignupError("Google couldn't confirm the sign-in. Please try again.")
    if claims.get("email_verified") is not True:
        raise SignupError("Google hasn't verified that email address. Use another way to sign in.", "unverified")
    try:
        entry["email"] = accounts.clean_email(claims.get("email"))
    except accounts.AccountError:
        entry["email"] = None
    if not entry["email"]:
        raise SignupError("Google didn't give an email address. Use another way to sign in.", "unverified")


def google_finish(key) -> str:
    """The email a completed Google sign-in proved, once."""
    with _lock:
        _trim(_google)
        entry = _google.pop(str(key or ""), None)
    if not entry or not entry.get("email"):
        raise SignupError("The Google sign-in expired. Please try again.", "expired")
    return entry["email"]


# ---------------------------------------------------------------------------
# The account
# ---------------------------------------------------------------------------

def sign_in(email: str, how: str, guest_id: int | None, ip: str, device: str = "") -> dict:
    """The proven owner of `email` is signed in: {token, username, created, guest_moved}. `guest_id`: this browser's guest, if any.
    No account with it yet: {choose, email}, and choose_login makes it with the username and password they pick."""
    with _lock:
        held = accounts.email_held(email)        # not by a free account that only typed it: that one gives way in choose_login
        name = accounts.username_by_email(email) if held else None
        if name is None:
            if held:
                raise SignupError("This account is disabled. Contact the admin.")
            if _full(f"new:{promos._net_key(ip)}", NEW_ACCOUNTS_PER_NETWORK):
                raise SignupError("Too many new accounts from this network today. Please try again tomorrow.")
            _trim(_chosen)
            ticket = secrets.token_urlsafe(24)
            _chosen[ticket] = {"email": email, "how": how, "until": time.time() + CHOOSE_SECONDS}
            return {"choose": ticket, "email": email, "guest_moved": False}
    acct = accounts.account(name) or {}
    if accounts.is_admin_account(name) or not acct.get("signup"):
        raise SignupError("This email belongs to an account with a username and password. Log in with those.")
    return _session(name, how, guest_id, device, False)


def choose_login(ticket, username, password, guest_id: int | None, ip: str, device: str = "") -> dict:
    """The account of someone sign_in told to choose a username and password. Answers like sign_in; a refused choice
    leaves the ticket for another try."""
    net = promos._net_key(ip)
    if not _allowed([(f"newtry:{net}", PASSWORD_TRIES_PER_NETWORK, 3600)]):    # it also tells whether a username is taken
        raise SignupError("Too many tries. Please wait a while and try again.")
    with _lock:
        _trim(_chosen)
        entry = _chosen.get(str(ticket or ""))
        if entry is None:
            raise SignupError("This took too long. Please start again with your email.")
        if _full(f"new:{net}", NEW_ACCOUNTS_PER_NETWORK):
            raise SignupError("Too many new accounts from this network today. Please try again tomorrow.")
        name = accounts.create_free_login(username, password, entry["email"], proven=entry["how"])
        _chosen.pop(str(ticket))
        _allowed([(f"new:{net}", NEW_ACCOUNTS_PER_NETWORK, 86400)])
    return _session(name, entry["how"], guest_id, device, True)


def _session(name: str, how: str, guest_id: int | None, device: str, created: bool) -> dict:
    moved = True
    if guest_id is not None and accounts.is_guest_id(guest_id):
        try:
            with _lock:                         # one at a time: two sign-ins with the same guest
                _bring_guest(int(guest_id), name, created)
        except Exception:
            moved = False                       # the browser keeps its guest cookie: the next sign-in tries again
            logger.exception("sign-up: guest %s couldn't be brought into %s", guest_id, name)   # never fails the sign-in
    return {"token": accounts.start_session(name, device, f"website, {how}"), "username": name, "created": created,
            "guest_moved": moved}


def password_account(username, password, email, ticket, code, guest_id: int | None, ip: str, device: str = "") -> dict:
    """A free account with a username, password and email, made on the checkout before buying (owner, 23 Dec 2026: "a
    signup or login should be required"). With the email key set the address must be confirmed: the first call sends a
    code and answers {ticket}, the second brings both back; the account gets the address the code proved, whatever is
    typed by then. Without the key the typed address is taken as it is. Answers like sign_in once the account is made."""
    net = promos._net_key(ip)
    if not _allowed([(f"newtry:{net}", PASSWORD_TRIES_PER_NETWORK, 3600)]):    # it also tells whether a username is taken
        raise SignupError("Too many tries. Please wait a while and try again.")
    email = email if isinstance(email, str) else ""
    confirm = options()["email"]

    def room(count: bool = False) -> None:
        keys = ((f"new:{net}", NEW_ACCOUNTS_PER_NETWORK), ("newpw:all", PASSWORD_ACCOUNTS_PER_DAY))
        if any(_full(k, n) for k, n in keys):
            raise SignupError("Too many new accounts today. Please try again tomorrow, or log in to an account you have.")
        if count:
            _allowed([(k, n, 86400) for k, n in keys])

    if confirm and not ticket:
        with _lock:
            room()
            _, address = accounts.check_free_login(username, password, email)
            if accounts.email_held(address):
                raise SignupError("Another account already uses that email address. Log in to it, or use another address.")
        return {"ticket": email_start(address, ip), "email": address, "guest_moved": False}
    with _lock:
        room()
        accounts.check_free_login(username, password, email)     # before the code is used up: it works once
        if confirm:
            email = email_check(ticket, code)
        name = accounts.create_free_login(username, password, email, proven="email" if confirm else "")     # a refused one uses nothing up
        room(count=True)
    return _session(name, "password", guest_id, device, True)


def _bring_guest(gid: int, name: str, created: bool) -> None:
    uid = accounts.account_data_id(name)
    status = subscriptions.credit_status(gid)          # its running trial, or None
    until = subscriptions.get_status(gid).get("premium_until")
    promos._set_trial(gid, keep="signup")               # first: from here on nothing deletes the guest's files
    data_migration.merge_user_data(gid, uid)
    # once per account; also when it was made earlier, as after a first try at moving that failed
    first = created or not subscriptions.get_status(uid).get("trial")
    if first and (accounts.account(name) or {}).get("access") == "free" and status and until and until > time.time():
        subscriptions.carry_trial(uid, until, int(status["remaining"]))
    subscriptions.end_trial(gid)
    logger.info("sign-up: guest %s is now account %s", gid, name)

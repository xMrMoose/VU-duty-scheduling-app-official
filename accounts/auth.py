"""Password checking and account creation.

SupabaseAuth talks to Supabase Auth's HTTP API with the project's secret key, from the server only. Supabase keeps the
passwords; this app never stores them. FakeAuth does the same in memory, for tests and local runs without Supabase.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import uuid

import httpx


class AuthError(Exception):
    """A sign-in or account step failed. The message is safe to show to the person using the app."""


# Supabase's replies that refuse a request without doing it: bad input, bad key, a weak password, its rate limit.
# Other errors (a proxy's 408, a 5xx) may come after the change was made.
REFUSED = {400, 401, 403, 422, 429}


class PasswordNotSaved(AuthError):
    """set_password failed and the password certainly wasn't changed: Supabase refused it, or the request never
    reached Supabase. Any other failure (a timeout, a server error) may have come after the password was saved."""


class SupabaseAuth:
    def __init__(self, url: str, secret_key: str, timeout: float = 15.0):
        self.base = url.rstrip("/") + "/auth/v1"
        headers = {"apikey": secret_key}
        self.legacy_key = secret_key.startswith("eyJ")
        if self.legacy_key:                         # legacy service_role key (a JWT) also goes in Authorization
            headers["Authorization"] = f"Bearer {secret_key}"
        self.client = httpx.Client(headers=headers, timeout=timeout)

    def _check(self, r: httpx.Response, what: str) -> dict:
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = {}
            msg = body.get("msg") or body.get("message") or body.get("error_description") or body.get("error") or ""
            code = body.get("error_code") or body.get("code") or ""
            if code in ("email_exists", "user_already_exists") or "already been registered" in str(msg):
                raise AuthError("That email already has an account.")
            if code == "weak_password" or ("password" in str(msg).lower() and r.status_code == 422):
                raise AuthError(f"Password not accepted: {msg}")
            if r.status_code == 429:                # Supabase's own rate limit
                raise AuthError(f"{what} failed: too many requests right now. Wait a few minutes and try again.")
            raise AuthError(f"{what} failed ({r.status_code}). Try again in a minute.")
        return r.json() if r.content else {}

    def create_user(self, email: str, password: str) -> str:
        """Create a confirmed account (no email is sent). Returns the new user's id."""
        r = self.client.post(f"{self.base}/admin/users",
                             json={"email": email, "password": password, "email_confirm": True})
        return self._check(r, "Creating the account")["id"]

    def sign_in(self, email: str, password: str, visitor: str | None = None) -> str | None:
        """The user's id if the email and password match, otherwise None.

        Every sign-in reaches Supabase from this server, so by default Supabase's sign-in rate limit counts the whole
        app as one address. With the visitor's address in Sb-Forwarded-For (needs a secret key, not a legacy one, and
        "Enable IP address forwarding" on in the Supabase dashboard, Authentication > Rate Limits), it counts each
        visitor separately."""
        headers = {"Sb-Forwarded-For": visitor} if visitor and not self.legacy_key else None
        r = self.client.post(f"{self.base}/token", params={"grant_type": "password"},
                             json={"email": email, "password": password}, headers=headers)
        if r.status_code in (400, 401):
            return None
        return self._check(r, "Signing in")["user"]["id"]

    def set_password(self, user_id: str, password: str) -> None:
        try:
            r = self.client.put(f"{self.base}/admin/users/{user_id}", json={"password": password})
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteError,
                httpx.WriteTimeout) as e:           # the request never got through
            raise PasswordNotSaved("Setting the password failed: the sign-in service couldn't be reached. "
                                   "Try again in a minute.") from e
        if r.status_code in REFUSED:                # nothing was saved
            try:
                self._check(r, "Setting the password")
            except AuthError as e:
                raise PasswordNotSaved(str(e)) from e
        self._check(r, "Setting the password")

    def delete_user(self, user_id: str) -> None:
        r = self.client.delete(f"{self.base}/admin/users/{user_id}")
        if r.status_code != 404:                    # already gone is fine
            self._check(r, "Removing the account")

    def find_user_id(self, email: str) -> str | None:
        """Look up an existing Supabase Auth user by email (used by the admin script)."""
        page = 1
        while True:
            r = self.client.get(f"{self.base}/admin/users", params={"page": page, "per_page": 200})
            users = self._check(r, "Listing accounts").get("users", [])
            for u in users:
                if (u.get("email") or "").lower() == email:
                    return u["id"]
            if len(users) < 200:
                return None
            page += 1


class FakeAuth:
    """In-memory stand-in for Supabase Auth, with salted scrypt password hashes."""

    def __init__(self):
        self.users: dict[str, dict] = {}            # user_id -> {email, salt, hash}

    @staticmethod
    def _hash(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)

    def create_user(self, email, password):
        if any(u["email"] == email for u in self.users.values()):
            raise AuthError("That email already has an account.")
        if len(password) < 6:
            raise AuthError("Password not accepted: too short")
        uid, salt = str(uuid.uuid4()), os.urandom(16)
        self.users[uid] = {"email": email, "salt": salt, "hash": self._hash(password, salt)}
        return uid

    def sign_in(self, email, password, visitor=None):
        for uid, u in self.users.items():
            if u["email"] == email and hmac.compare_digest(u["hash"], self._hash(password, u["salt"])):
                return uid
        return None

    def set_password(self, user_id, password):
        if len(password) < 6:
            raise PasswordNotSaved("Password not accepted: too short")
        u = self.users[user_id]
        u["salt"] = os.urandom(16)
        u["hash"] = self._hash(password, u["salt"])

    def delete_user(self, user_id):
        self.users.pop(user_id, None)

    def find_user_id(self, email):
        return next((uid for uid, u in self.users.items() if u["email"] == email), None)

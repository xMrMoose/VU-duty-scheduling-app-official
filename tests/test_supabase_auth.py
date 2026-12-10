"""Checks the real Supabase Auth connection: create a throwaway user, sign in, change the password, delete the user.
Runs only when SUPABASE_URL and SUPABASE_SECRET_KEY are set (in .env or the environment); skipped otherwise.
The user's email is @example.com (no real inbox) and the user is always deleted at the end.
"""
import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from accounts import AuthError, SupabaseAuth, supabase_settings  # noqa: E402

SETTINGS = supabase_settings()
pytestmark = pytest.mark.skipif(SETTINGS is None, reason="Supabase Auth not configured")


def test_supabase_auth_round_trip():
    auth = SupabaseAuth(*SETTINGS)
    email = f"test-{secrets.token_hex(6)}@example.com"
    pw1, pw2 = secrets.token_urlsafe(12), secrets.token_urlsafe(12)
    user_id = auth.create_user(email, pw1)
    try:
        assert auth.sign_in(email, pw1) == user_id
        assert auth.sign_in(email, "definitely-wrong-password") is None
        with pytest.raises(AuthError):
            auth.create_user(email, pw1)                       # same email twice
        auth.set_password(user_id, pw2)
        assert auth.sign_in(email, pw1) is None
        assert auth.sign_in(email, pw2) == user_id
        assert auth.find_user_id(email) == user_id
    finally:
        auth.delete_user(user_id)
    assert auth.sign_in(email, pw2) is None
    assert auth.find_user_id(email) is None

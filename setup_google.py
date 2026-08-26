"""
Turn on Google sign-in.

Asks for the two values Google gives you, checks they look right, and writes
them to .env. Run it, then restart the server.

    python setup_google.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".env"

REDIRECT = "http://127.0.0.1:8000/api/auth/google/callback"

STEPS = f"""
Google sign-in setup
====================

I cannot create these for you - an OAuth client belongs to your own Google
account and the console needs you signed in. It takes about two minutes.

  1. Open  https://console.cloud.google.com/apis/credentials

  2. Create credentials  ->  OAuth client ID  ->  Web application
     (if it asks you to configure a consent screen first: choose External,
      fill in an app name and your own email, and save - you do not need to
      submit it for verification to use it yourself)

  3. Under "Authorised redirect URIs" click ADD URI and paste EXACTLY:

         {REDIRECT}

     Google compares this character for character. A trailing slash, or
     localhost instead of 127.0.0.1, and sign-in will fail.

  4. Click Create. Google shows a client ID and a client secret.
     Paste them below.
"""


def ask(label: str, validate) -> str:
    while True:
        try:
            value = input(f"  {label}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n  cancelled - nothing was written.")
            sys.exit(1)
        if not value:
            print("     (nothing entered - press Ctrl+C to cancel)")
            continue
        problem = validate(value)
        if problem:
            print(f"     {problem}")
            continue
        return value


def check_id(v: str) -> str | None:
    if not v.endswith(".apps.googleusercontent.com"):
        return "that does not look like a client ID - it should end in " \
               ".apps.googleusercontent.com"
    return None


def check_secret(v: str) -> str | None:
    if len(v) < 12:
        return "that looks too short to be a client secret"
    if v.endswith(".apps.googleusercontent.com"):
        return "that is the client ID again - the secret is the other value"
    return None


def merge_env(existing: str, values: dict[str, str]) -> str:
    """Replace the keys we manage; leave every other line exactly as it was."""
    lines = existing.splitlines()
    out, seen = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in values.items():
        if key not in seen:
            out.append(f"{key}={value}")
    return "\n".join(out).strip() + "\n"


def main() -> int:
    print(STEPS)
    client_id = ask("Client ID    ", check_id)
    secret = ask("Client secret", check_secret)

    existing = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    if existing and "GOOGLE_CLIENT_ID" in existing:
        print("\n  .env already has Google credentials; replacing them.")

    ENV.write_text(merge_env(existing, {
        "GOOGLE_CLIENT_ID": client_id,
        "GOOGLE_CLIENT_SECRET": secret,
        "GOOGLE_REDIRECT_URI": REDIRECT,
    }), encoding="utf-8")

    print(f"""
  Written to {ENV}

  Now restart the server:

      python backend/main.py        (or re-run start.bat)

  Then reload the page. "Continue with Google" appears on both the sign-in and
  create-account tabs. To confirm the server picked it up:

      curl http://127.0.0.1:8000/api/auth/config

  should report  "google": true

  Note: .env is gitignored, so these never reach GitHub. If you deploy this
  somewhere public, create a SECOND OAuth client with that site's redirect URI
  rather than reusing this one.
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())

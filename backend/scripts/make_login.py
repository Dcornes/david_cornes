"""Make the live site's sign-in settings (app/auth.py): run it yourself, then paste its two lines into
Render's environment (Dashboard > the service > Environment), never into the repository.

    cd backend
    .venv/Scripts/python scripts/make_login.py

It asks for a password (twice, not shown), and prints:
- LOGIN_PASSWORD_HASH: the password's scrypt hash (the password itself isn't kept);
- LOGIN_TOTP_SECRET: a new authenticator secret, with an otpauth:// link. Add it to an authenticator
  app (Google Authenticator, 1Password, Authy...): type the secret in as a "setup key" (time based,
  6 digits), or turn the link into a QR code on your own computer. Then it checks a code from the app.
Running it again makes a new secret: the old one stops working once Render has the new one.
"""

import base64
import getpass
import secrets
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import auth  # noqa: E402

MIN_LENGTH = 12


def main() -> None:
    password = getpass.getpass(f"Password (at least {MIN_LENGTH} characters): ")
    if len(password) < MIN_LENGTH:
        sys.exit(f"Too short: use at least {MIN_LENGTH} characters.")
    if getpass.getpass("Again: ") != password:
        sys.exit("They don't match.")
    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    label = quote("davidcornes.com:trading")
    link = f"otpauth://totp/{label}?secret={secret}&issuer={quote('davidcornes.com')}&digits=6&period=30"
    print("\nAdd this to your authenticator app (setup key, time based):")
    print(f"  {' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))}")
    print(f"  or as a link: {link}")
    code = input("\nThen type the 6-digit code it shows, to check: ")
    if auth.check_code(code, secret) is None:
        sys.exit("That code doesn't match: check the app's clock and the secret, and run this again.")
    print("\nIt works. Paste these into Render's environment (and keep them out of the repository):\n")
    print(f"LOGIN_PASSWORD_HASH={auth.hash_password(password)}")
    print(f"LOGIN_TOTP_SECRET={secret}")
    print("TRADING_PAGE=live")


if __name__ == "__main__":
    main()

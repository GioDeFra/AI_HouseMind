"""Pairing a PC of the home for training (D-46, D-54).

The administrator gets a six-digit code, valid ten minutes, and types it on the PC, as when pairing a
Bluetooth device. The PC exchanges it once for a long token and keeps it. Only hashes are stored, a code
works once, and after five wrong attempts it stops working.

The control page shows the code ("Pair a PC"); in development it is also printed by:
    docker compose -f deploy/compose.yaml exec forecaster python -m housemind.forecaster.pairing
"""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from housemind.common.times import utc_text

CODE_VALID = timedelta(minutes=10)
MAX_ATTEMPTS = 5


def digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def new_code(db, now=None):
    now = now or datetime.now(UTC)
    code = f"{secrets.randbelow(10**6):06d}"
    with db:
        db.execute("DELETE FROM pairing_codes")  # one code at a time
        db.execute(
            "INSERT INTO pairing_codes (code_hash, expires_at) VALUES (?, ?)",
            (digest(code), utc_text(now + CODE_VALID)),
        )
    return code


def pair(db, code, name, now=None):
    """Exchange a valid code for a token; None if the code is wrong, expired or used up."""
    now = now or datetime.now(UTC)
    row = db.execute("SELECT * FROM pairing_codes").fetchone()
    if row is None or datetime.fromisoformat(row["expires_at"]) < now or row["attempts"] >= MAX_ATTEMPTS:
        return None
    if not hmac.compare_digest(row["code_hash"], digest(str(code))):
        with db:
            db.execute("UPDATE pairing_codes SET attempts = attempts + 1")
        return None
    token = secrets.token_urlsafe(32)
    with db:
        db.execute("DELETE FROM pairing_codes")
        db.execute(
            "INSERT INTO trainer_tokens (token_hash, name, created_at) VALUES (?, ?, ?)",
            (digest(token), str(name)[:60], utc_text(now)),
        )
    return token


def forget_pc(db, name):
    """Disconnect a paired PC (HOUSE-162): its token stops working; return whether there was one by that name."""
    with db:
        return db.execute("DELETE FROM trainer_tokens WHERE name = ?", (str(name),)).rowcount > 0


def known_token(db, token, now=None):
    if not token:
        return False
    hashed = digest(token)
    with db:
        found = db.execute(
            "UPDATE trainer_tokens SET last_seen_at = ? WHERE token_hash = ?",
            (utc_text(now or datetime.now(UTC)), hashed),
        ).rowcount
    return found == 1


def main():
    from housemind.common.settings import Settings
    from housemind.common.store import open_store
    from housemind.forecaster.schema import MIGRATIONS

    settings = Settings.from_env()
    db = open_store(settings.database("forecaster"), MIGRATIONS)
    print(f"Pairing code: {new_code(db)} (valid {int(CODE_VALID.total_seconds() // 60)} minutes)")


if __name__ == "__main__":
    main()

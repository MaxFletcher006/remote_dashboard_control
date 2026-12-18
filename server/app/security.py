"""Password hashing, admin JWTs and agent tokens. No app imports, so the CLI works without a .env."""
import hashlib
import hmac
import os
import secrets
import time

import jwt


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt:{salt.hex()}:{dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, hash_hex = stored.split(":")
        if scheme != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def create_token(subject: str, secret: str, ttl_minutes: int) -> str:
    now = int(time.time())
    return jwt.encode({"sub": subject, "iat": now, "exp": now + ttl_minutes * 60}, secret, algorithm="HS256")


def decode_token(token: str, secret: str) -> str | None:
    try:
        return jwt.decode(token, secret, algorithms=["HS256"]).get("sub")
    except jwt.PyJWTError:
        return None


def new_agent_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    # Agent tokens are long random strings, so a plain SHA-256 is enough.
    return hashlib.sha256(token.encode()).hexdigest()


if __name__ == "__main__":
    import getpass

    pw = getpass.getpass("New admin password: ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("Passwords do not match")
    print("\nADMIN_PASSWORD_HASH=" + hash_password(pw))

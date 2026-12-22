import hashlib
import hmac
import os
import secrets

_PLACEHOLDER_SECRETS = {"", "changeme", "your-secret-key-here"}
_PBKDF2_PREFIX = "pbkdf2_sha256"
_DEFAULT_ITERATIONS = 260_000


def load_secret_key() -> str:
    """
    Load the JWT signing secret from SECRET_KEY.
    Never falls back to a hardcoded static string; rejects missing/placeholder
    secrets in production/Vercel and generates an ephemeral secret otherwise.
    """
    secret = os.getenv("SECRET_KEY", "").strip()
    if secret not in _PLACEHOLDER_SECRETS:
        return secret

    is_prod = (
        os.getenv("ENVIRONMENT", "").strip().lower() == "production"
        or bool(os.getenv("VERCEL"))
    )
    if is_prod:
        raise RuntimeError(
            "SECRET_KEY environment variable must be set to a strong non-default value in production"
        )

    print("[auth] WARNING: SECRET_KEY is unset or placeholder; generated ephemeral key for this process")
    return secrets.token_urlsafe(32)


def hash_password(password: str, *, iterations: int = _DEFAULT_ITERATIONS) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{_PBKDF2_PREFIX}${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored pbkdf2_sha256$<iter>$<salt>$<hash> string."""
    try:
        scheme, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if scheme != _PBKDF2_PREFIX:
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False

    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(derived, expected)


def verify_configured_credentials(username: str, password: str) -> bool:
    """
    Verify username/password against AUTH_USERNAME and AUTH_PASSWORD_HASH (or AUTH_PASSWORD).
    Raises RuntimeError if server credentials are not configured.
    """
    configured_user = os.getenv("AUTH_USERNAME", "").strip()
    configured_hash = os.getenv("AUTH_PASSWORD_HASH", "").strip()
    configured_plain = os.getenv("AUTH_PASSWORD", "")

    if not configured_user or (not configured_hash and not configured_plain):
        raise RuntimeError(
            "Authentication credentials are not configured (set AUTH_USERNAME and AUTH_PASSWORD_HASH or AUTH_PASSWORD)"
        )

    user_ok = hmac.compare_digest(username.encode("utf-8"), configured_user.encode("utf-8"))
    if configured_hash:
        pass_ok = verify_password(password, configured_hash)
    else:
        pass_ok = hmac.compare_digest(password.encode("utf-8"), configured_plain.encode("utf-8"))

    return user_ok and pass_ok


if __name__ == "__main__":
    import getpass

    pw = getpass.getpass("Password to hash: ")
    print(hash_password(pw))

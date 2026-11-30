"""Create an argon2id hash for the admin password (put the output in ADMIN_PASSWORD_HASH).

    python scripts/hash_password.py
The password is read without echo and never written anywhere.
"""
import getpass

from argon2 import PasswordHasher

pw = getpass.getpass("New admin password (min 12 chars): ")
if len(pw) < 12:
    raise SystemExit("Password too short - use at least 12 characters.")
if pw != getpass.getpass("Repeat password: "):
    raise SystemExit("Passwords don't match.")
print(PasswordHasher().hash(pw))

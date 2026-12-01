"""Offline token tool for SEGB administrators (AUTH_MODE=local).

Create a signing key pair once, keep the private key off the server, and put only the public key in the backend
keyring:

    python -m tools.generate_jwt keygen --kid 2026-lab
    python -m tools.generate_jwt --private-key-file 2026-lab.key --kid 2026-lab --username robot1 --role logger
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives import serialization

from core.local_auth import DEFAULT_AUDIENCE, DEFAULT_ISSUER, KeyringError, algorithm_for_key, generate_keypair
from core.roles import Role

DEFAULT_TTL_SECONDS = 3600
MIN_TTL_SECONDS = 60
MAX_TTL_SECONDS = 60 * 60 * 24 * 30
KID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _parse_token_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sign a SEGB token with a private key. Create the key pair first with the `keygen` command.",
    )
    parser.add_argument("--private-key-file", required=True, help="PEM private key created by `keygen`.")
    parser.add_argument("--kid", required=True, help="Key id. Must match the <kid>.pub file in the backend keyring.")
    parser.add_argument("--username", required=True, help="Username claim to embed in the token.")
    parser.add_argument("--name", default=None, help="Optional display name claim.")
    parser.add_argument(
        "--role",
        dest="roles",
        action="append",
        required=True,
        choices=[role.value for role in Role],
        help="Role claim. Repeat for multiple roles (e.g. --role admin --role auditor).",
    )
    parser.add_argument(
        "--expires-in",
        type=int,
        default=DEFAULT_TTL_SECONDS,
        help=f"Token TTL in seconds ({MIN_TTL_SECONDS}..{MAX_TTL_SECONDS}). Prefer short TTLs for people.",
    )
    parser.add_argument(
        "--not-before-delay",
        type=int,
        default=0,
        help="Seconds to delay token validity from now (default: 0).",
    )
    parser.add_argument(
        "--issuer",
        default=os.getenv("SEGB_TOKEN_ISSUER") or DEFAULT_ISSUER,
        help="`iss` claim. Must match SEGB_TOKEN_ISSUER on the backend (default: SEGB_TOKEN_ISSUER or 'segb').",
    )
    parser.add_argument(
        "--audience",
        default=os.getenv("SEGB_TOKEN_AUDIENCE") or DEFAULT_AUDIENCE,
        help="`aud` claim. Must match SEGB_TOKEN_AUDIENCE on the backend (default: SEGB_TOKEN_AUDIENCE or 'segb').",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print metadata as JSON (token, claims, and expiration timestamp).",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def _parse_keygen_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="generate_jwt keygen",
        description="Create a signing key pair. Keep <kid>.key private; copy only <kid>.pub to the backend keyring.",
    )
    parser.add_argument("--kid", required=True, help="Key id, also used as the file name (for example 2026-lab).")
    parser.add_argument("--kind", choices=["ed25519", "rsa"], default="ed25519", help="Key type (default: ed25519).")
    parser.add_argument("--out-dir", default=".", help="Directory for the two files (default: current directory).")
    return parser.parse_args(list(argv))


def _validate_kid(kid: str) -> None:
    if not KID_PATTERN.match(kid):
        raise ValueError(
            "--kid must be 1-64 characters: letters, digits, '.', '_' or '-', starting with a letter or digit."
        )


def _validate_inputs(args: argparse.Namespace) -> None:
    if not args.username.strip():
        raise ValueError("--username cannot be empty.")
    _validate_kid(args.kid)
    if not args.issuer.strip() or not args.audience.strip():
        raise ValueError("--issuer and --audience cannot be empty.")
    if args.expires_in < MIN_TTL_SECONDS or args.expires_in > MAX_TTL_SECONDS:
        raise ValueError(f"--expires-in must be between {MIN_TTL_SECONDS} and {MAX_TTL_SECONDS} seconds.")
    if args.not_before_delay < 0:
        raise ValueError("--not-before-delay must be >= 0.")


def _load_private_key(path: str) -> object:
    key_path = Path(path)
    try:
        data = key_path.read_bytes()
        mode = stat.S_IMODE(key_path.stat().st_mode)
    except OSError as error:
        raise ValueError(f"Cannot read the private key: {error.strerror or error}") from error
    if mode & 0o077:
        print(f"Warning: {path} is readable by other users. Run: chmod 600 {path}", file=sys.stderr)
    try:
        return serialization.load_pem_private_key(data, password=None)
    except (ValueError, TypeError) as error:
        raise ValueError("The private key file is not an unencrypted PEM private key.") from error


def _build_payload(args: argparse.Namespace) -> dict[str, object]:
    now = int(time.time())
    roles = list(dict.fromkeys(args.roles))

    payload: dict[str, object] = {
        "username": args.username.strip(),
        "roles": roles,
        "iss": args.issuer.strip(),
        "aud": args.audience.strip(),
        "iat": now,
        "nbf": now + args.not_before_delay,
        "exp": now + args.expires_in,
        "jti": uuid4().hex,
    }
    if args.name:
        payload["name"] = args.name.strip()
    return payload


def _format_exp(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _write_new_file(path: Path, data: bytes, *, mode: int) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


def _keygen(argv: Sequence[str]) -> int:
    args = _parse_keygen_args(argv)
    try:
        _validate_kid(args.kid)
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        private_path = out_dir / f"{args.kid}.key"
        public_path = out_dir / f"{args.kid}.pub"
        private_pem, public_pem = generate_keypair(args.kind)
        _write_new_file(private_path, private_pem, mode=0o600)
        try:
            _write_new_file(public_path, public_pem, mode=0o644)
        except FileExistsError:
            private_path.unlink()
            raise
    except FileExistsError as error:
        print(f"Error: {error.filename} already exists. Choose another --kid or --out-dir.", file=sys.stderr)
        return 2
    except (ValueError, KeyringError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    print(f"Private key: {private_path}  (keep it off the server)")
    print(f"Public key:  {public_path}  (copy it to the backend directory set in SEGB_LOCAL_PUBLIC_KEYS)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "keygen":
        return _keygen(arguments[1:])

    args = _parse_token_args(arguments)
    try:
        _validate_inputs(args)
        private_key = _load_private_key(args.private_key_file)
        algorithm = algorithm_for_key(private_key)
        payload = _build_payload(args)
        token = jwt.encode(payload, private_key, algorithm=algorithm, headers={"kid": args.kid})  # type: ignore[arg-type]
    except (ValueError, KeyringError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    if args.json:
        output = {
            "token": token,
            "username": payload["username"],
            "roles": payload["roles"],
            "kid": args.kid,
            "exp": payload["exp"],
            "exp_utc": _format_exp(int(payload["exp"])),  # type: ignore[call-overload]
            "algorithm": algorithm,
        }
        print(json.dumps(output, ensure_ascii=True))
    else:
        print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

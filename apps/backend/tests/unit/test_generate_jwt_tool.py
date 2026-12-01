import argparse
import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import jwt

from core.auth_types import TokenRejectedError
from core.local_auth import LocalVerifier, load_keyring
from tools.generate_jwt import _build_payload, _validate_inputs, main


def _args(**overrides: object) -> argparse.Namespace:
    data = {
        "private_key_file": "unused.key",
        "kid": "2026-lab",
        "username": "admin_user",
        "name": "Admin User",
        "roles": ["admin"],
        "expires_in": 3600,
        "not_before_delay": 0,
        "issuer": "segb",
        "audience": "segb",
        "json": False,
    }
    data.update(overrides)
    return argparse.Namespace(**data)


class TestPayload(unittest.TestCase):
    def test_build_payload_deduplicates_roles_and_sets_issuer_and_audience(self) -> None:
        uuid_mock = Mock()
        uuid_mock.hex = "fixed-jti"
        with patch("tools.generate_jwt.time.time", return_value=1_700_000_000), patch(
            "tools.generate_jwt.uuid4", return_value=uuid_mock
        ):
            payload = _build_payload(_args(roles=["admin", "admin", "auditor"]))

        self.assertEqual(
            payload,
            {
                "username": "admin_user",
                "roles": ["admin", "auditor"],
                "iss": "segb",
                "aud": "segb",
                "iat": 1_700_000_000,
                "nbf": 1_700_000_000,
                "exp": 1_700_003_600,
                "jti": "fixed-jti",
                "name": "Admin User",
            },
        )

    def test_validate_inputs_rejects_bad_values(self) -> None:
        for overrides, message in (
            ({"username": "  "}, "--username"),
            ({"kid": "../escape"}, "--kid"),
            ({"kid": ""}, "--kid"),
            ({"issuer": " "}, "--issuer"),
            ({"expires_in": 5}, "--expires-in"),
            ({"expires_in": 10**9}, "--expires-in"),
            ({"not_before_delay": -1}, "--not-before-delay"),
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, message):
                _validate_inputs(_args(**overrides))


class TestKeygenAndSigning(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def _keygen(self, kid: str = "2026-lab", *extra: str) -> int:
        return main(["keygen", "--kid", kid, "--out-dir", str(self.dir), *extra])

    def _sign(self, kid: str = "2026-lab", *extra: str) -> dict[str, object]:
        with patch("tools.generate_jwt.print") as print_mock:
            code = main(
                ["--private-key-file", str(self.dir / f"{kid}.key"), "--kid", kid, "--username", "robot1",
                 "--role", "logger", "--json", *extra]
            )
        self.assertEqual(code, 0)
        return json.loads(print_mock.call_args.args[0])

    def test_keygen_writes_a_private_key_only_the_owner_can_read(self) -> None:
        self.assertEqual(self._keygen(), 0)

        mode = stat.S_IMODE(os.stat(self.dir / "2026-lab.key").st_mode)
        self.assertEqual(mode & 0o077, 0)
        self.assertTrue((self.dir / "2026-lab.pub").read_bytes().startswith(b"-----BEGIN PUBLIC KEY-----"))

    def test_keygen_never_overwrites_a_key(self) -> None:
        self.assertEqual(self._keygen(), 0)
        original = (self.dir / "2026-lab.key").read_bytes()

        self.assertEqual(self._keygen(), 2)
        self.assertEqual((self.dir / "2026-lab.key").read_bytes(), original)

    def test_keygen_refuses_a_path_like_kid(self) -> None:
        self.assertEqual(self._keygen("../x"), 2)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_signed_token_verifies_against_the_keyring_built_from_the_same_directory(self) -> None:
        for kind in ("ed25519", "rsa"):
            with self.subTest(kind=kind):
                kid = f"key-{kind}"
                self.assertEqual(self._keygen(kid, "--kind", kind), 0)
                result = self._sign(kid, "--expires-in", "600")

                verifier = LocalVerifier(load_keyring(str(self.dir)), issuer="segb", audience="segb")
                identity = asyncio.run(verifier.verify(result["token"]))  # type: ignore[arg-type]
                self.assertEqual((identity.username, identity.roles), ("robot1", ["logger"]))
                self.assertEqual(result["kid"], kid)
                self.assertEqual(jwt.get_unverified_header(result["token"])["kid"], kid)  # type: ignore[arg-type]

    def test_a_token_for_another_audience_is_rejected(self) -> None:
        self.assertEqual(self._keygen(), 0)
        result = self._sign("2026-lab", "--audience", "someone-else")

        verifier = LocalVerifier(load_keyring(str(self.dir)), issuer="segb", audience="segb")
        with self.assertRaises(TokenRejectedError):
            asyncio.run(verifier.verify(result["token"]))  # type: ignore[arg-type]

    def test_signing_fails_cleanly_without_a_usable_private_key(self) -> None:
        missing = main(["--private-key-file", str(self.dir / "nope.key"), "--kid", "k", "--username", "u",
                        "--role", "logger"])
        (self.dir / "garbage.key").write_text("not a key", encoding="utf-8")
        garbage = main(["--private-key-file", str(self.dir / "garbage.key"), "--kid", "k", "--username", "u",
                        "--role", "logger"])

        self.assertEqual((missing, garbage), (2, 2))

    def test_signing_rejects_a_public_key_file(self) -> None:
        self.assertEqual(self._keygen(), 0)
        code = main(["--private-key-file", str(self.dir / "2026-lab.pub"), "--kid", "2026-lab", "--username", "u",
                     "--role", "logger"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()

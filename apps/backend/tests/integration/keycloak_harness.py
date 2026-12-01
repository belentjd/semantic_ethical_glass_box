"""Disposable Keycloak for opt-in OIDC integration tests.

It stands in for EGI Check-in (which is Keycloak based): one realm, one client that SEGB treats as its own resource
(`segb`), and several service-account clients that differ in what their tokens carry. Like the Virtuoso harness, every
instance has its own container, a random admin password and a loopback port chosen by Docker. Nothing shared is
touched.

Run with ``SEGB_INTEGRATION=1``; needs a working ``docker`` CLI.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path

KEYCLOAK_IMAGE = (
    "quay.io/keycloak/keycloak:26.4@sha256:9409c59bdfb65dbffa20b11e6f18b8abb9281d480c7ca402f51ed3d5977e6007"
)
CONTAINER_PORT = 8080
NAME_PREFIX = "segb-it-kc-"
LABEL_KEY = "segb.integration-test"
REALM = "segb-test"
IMPORT_DIR = "/opt/keycloak/data/import"
SEGB_CLIENT = "segb"  # the audience SEGB requires in `aud`

ENTITLEMENT_PREFIX = "urn:mace:egi.eu:group:vo.chcloud.eu:segb"
LOGGER = f"{ENTITLEMENT_PREFIX}:role=logger#aai.egi.eu"
AUDITOR = f"{ENTITLEMENT_PREFIX}:role=auditor#aai.egi.eu"
ADMIN = f"{ENTITLEMENT_PREFIX}:role=admin#aai.egi.eu"
UNRELATED = "urn:mace:egi.eu:group:vo.other.eu:role=member#aai.egi.eu"

DockerRunner = Callable[[list[str]], subprocess.CompletedProcess]


def _docker(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True)


def _audience_mapper() -> dict:
    return {
        "name": "segb-audience",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {
            "included.client.audience": SEGB_CLIENT,
            "id.token.claim": "false",
            "access.token.claim": "true",
        },
    }


def _entitlement_mapper(value: str | list[str], *, in_access_token: bool = True) -> dict:
    """A claim named like the one EGI uses. A list is emitted as a JSON array, a string as a plain string."""
    as_list = isinstance(value, list)
    return {
        "name": "entitlement",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-hardcoded-claim-mapper",
        "config": {
            "claim.name": "eduperson_entitlement",
            "claim.value": json.dumps(value) if as_list else value,
            "jsonType.label": "JSON" if as_list else "String",
            "access.token.claim": "true" if in_access_token else "false",
            "id.token.claim": "false",
            "userinfo.token.claim": "true",
        },
    }


def _service_client(
    client_id: str, secret: str, mappers: list[dict], *, default_scopes: list[str] | None = None
) -> dict:
    document = {
        "clientId": client_id,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": False,
        "secret": secret,
        "serviceAccountsEnabled": True,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "protocolMappers": mappers,
    }
    if default_scopes is not None:
        document["defaultClientScopes"] = default_scopes
    return document


def realm_document(secret: str) -> dict:
    """The realm every test runs against. Each service client models one situation SEGB must handle."""
    return {
        "realm": REALM,
        "enabled": True,
        "sslRequired": "none",
        "clients": [
            {"clientId": SEGB_CLIENT, "enabled": True, "bearerOnly": True},
            # The Narratia backend: audience for SEGB, a list of entitlements with one that maps to `logger`.
            _service_client("narratia-backend", secret, [_audience_mapper(), _entitlement_mapper([UNRELATED, LOGGER])]),
            _service_client("auditor-svc", secret, [_audience_mapper(), _entitlement_mapper(AUDITOR)]),
            _service_client("admin-svc", secret, [_audience_mapper(), _entitlement_mapper(ADMIN)]),
            # Valid token, but no entitlement SEGB maps to a role.
            _service_client("no-role-svc", secret, [_audience_mapper(), _entitlement_mapper(UNRELATED)]),
            # Like EGI today: no `aud` claim at all. Keycloak adds `aud: account` through its default `roles` scope,
            # so this client drops the default scopes.
            _service_client("no-audience-svc", secret, [_entitlement_mapper(LOGGER)], default_scopes=[]),
            # Entitlements only at the UserInfo endpoint, not in the access token.
            _service_client(
                "userinfo-svc", secret, [_audience_mapper(), _entitlement_mapper(LOGGER, in_access_token=False)]
            ),
        ],
    }


class KeycloakTestInstance:
    """A disposable Keycloak, usable as a context manager."""

    def __init__(
        self,
        *,
        docker: DockerRunner = _docker,
        image: str = KEYCLOAK_IMAGE,
        timeout_s: float = 240.0,
    ) -> None:
        self.run_id = uuid.uuid4().hex[:12]
        self.container_name = f"{NAME_PREFIX}{self.run_id}"
        self.admin_password = secrets.token_hex(8)
        self.client_secret = secrets.token_urlsafe(24)
        self.image = image
        self.timeout_s = timeout_s
        self._docker = docker
        self._created = False
        self._host_port: str | None = None

    @property
    def _label(self) -> str:
        return f"{LABEL_KEY}={self.run_id}"

    @property
    def base_url(self) -> str:
        if self._host_port is None:
            raise RuntimeError("Keycloak test instance is not started.")
        return f"http://127.0.0.1:{self._host_port}"

    @property
    def issuer(self) -> str:
        return f"{self.base_url}/realms/{REALM}"

    @property
    def token_url(self) -> str:
        return f"{self.issuer}/protocol/openid-connect/token"

    def start(self) -> KeycloakTestInstance:
        try:
            self._created = True
            self._docker(
                [
                    "create",
                    "--name", self.container_name,
                    "--label", self._label,
                    "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin",
                    "-e", f"KC_BOOTSTRAP_ADMIN_PASSWORD={self.admin_password}",
                    "-p", f"127.0.0.1::{CONTAINER_PORT}",
                    self.image,
                    "start-dev",
                    "--import-realm",
                ]
            )
            with tempfile.TemporaryDirectory(prefix="segb-it-kc-") as directory:
                realm_file = Path(directory) / f"{REALM}-realm.json"
                realm_file.write_text(json.dumps(realm_document(self.client_secret)), encoding="utf-8")
                # The image has no import directory yet. Copying a whole directory creates it.
                self._docker(["cp", f"{directory}/.", f"{self.container_name}:{IMPORT_DIR}"])
            self._docker(["start", self.container_name])
            mapping = self._docker(["port", self.container_name, f"{CONTAINER_PORT}/tcp"]).stdout
            self._host_port = mapping.splitlines()[0].rsplit(":", 1)[1].strip()
            self._wait_until_ready()
        except BaseException:
            self.stop()
            raise
        return self

    def _wait_until_ready(self) -> None:
        url = f"{self.issuer}/.well-known/openid-configuration"
        deadline = time.monotonic() + self.timeout_s
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=3) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, OSError) as error:
                last_error = error
            running = self._docker(["inspect", "-f", "{{.State.Running}}", self.container_name]).stdout.strip()
            if running != "true":
                logs = self._docker(["logs", "--tail", "40", self.container_name])
                raise RuntimeError(f"Keycloak exited before it was ready:\n{logs.stdout}{logs.stderr}")
            time.sleep(2)
        raise TimeoutError(f"Keycloak did not become ready at {url}: {last_error}")

    def stop(self) -> None:
        """Remove this instance's container and nothing else."""
        if self._created:
            try:
                self._docker(["rm", "-f", "-v", self.container_name])
            except subprocess.CalledProcessError:
                pass
            self._created = False
        self._host_port = None

    def __enter__(self) -> KeycloakTestInstance:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

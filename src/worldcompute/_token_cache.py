"""Persist OAuth refresh grants in the operating system credential store."""

from __future__ import annotations

import json
from dataclasses import dataclass


_SERVICE = "worldcompute-python.oauth.refresh.v1"


class TokenStoreUnavailable(Exception):
    """The operating system credential store cannot be used here."""


@dataclass(frozen=True)
class CachedGrant:
    refresh_token: str
    resource: str
    scopes: frozenset[str]
    grant_id: str = ""


class KeyringTokenStore:
    """Keep one SDK grant per World Compute website origin."""

    def __init__(self, origin: str):
        self.account = f"world-compute-python@{origin}"

    @staticmethod
    def _keyring():
        try:
            import keyring

            backend = keyring.get_keyring()
            module = type(backend).__module__
            if module.startswith(("keyrings.alt.", "keyring.backends.fail", "keyring.backends.null")):
                raise TokenStoreUnavailable
            # A chained backend may contain the opt-in, potentially plaintext
            # keyrings.alt package. Do not write credentials through that chain.
            for candidate in getattr(backend, "backends", ()):
                if type(candidate).__module__.startswith("keyrings.alt."):
                    raise TokenStoreUnavailable
            return keyring
        except (ImportError, RuntimeError, OSError) as error:
            raise TokenStoreUnavailable from error

    def load(self) -> CachedGrant | None:
        keyring = self._keyring()
        try:
            value = keyring.get_password(_SERVICE, self.account)
        except (keyring.errors.KeyringError, RuntimeError, OSError) as error:
            raise TokenStoreUnavailable from error
        if value is None:
            return None
        try:
            data = json.loads(value)
            if data.get("version") != 1:
                return None
            refresh_token = data["refresh_token"]
            resource = data["resource"]
            scopes = data["scopes"]
            grant_id = data.get("grant_id", "")
            if (not isinstance(refresh_token, str) or not refresh_token
                    or not isinstance(resource, str) or not resource.startswith("https://")
                    or not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes)
                    or not isinstance(grant_id, str)):
                return None
            return CachedGrant(refresh_token, resource, frozenset(scopes), grant_id)
        except (ValueError, TypeError, KeyError, AttributeError):
            return None

    def save(self, grant: CachedGrant) -> None:
        keyring = self._keyring()
        value = json.dumps({"version": 1, "refresh_token": grant.refresh_token,
                            "resource": grant.resource, "scopes": sorted(grant.scopes),
                            "grant_id": grant.grant_id})
        try:
            keyring.set_password(_SERVICE, self.account, value)
        except (keyring.errors.KeyringError, RuntimeError, OSError) as error:
            raise TokenStoreUnavailable from error

    def delete(self) -> None:
        keyring = self._keyring()
        try:
            keyring.delete_password(_SERVICE, self.account)
        except keyring.errors.PasswordDeleteError as error:
            # Some backends use this error both for a missing entry and a
            # failed deletion. Confirm absence before reporting success.
            try:
                if keyring.get_password(_SERVICE, self.account) is None:
                    return
            except (keyring.errors.KeyringError, RuntimeError, OSError):
                pass
            raise TokenStoreUnavailable from error
        except (keyring.errors.KeyringError, RuntimeError, OSError) as error:
            raise TokenStoreUnavailable from error

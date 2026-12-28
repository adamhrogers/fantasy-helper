"""Platform logins, encrypted at rest and bound to their owner (ADR 0007).

Plaintext exists only in memory, as domain objects with SecretStr fields.
"""

import json
import uuid
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import Platform
from fantasy_helper.domain.users import EspnCredentials, Service
from fantasy_helper.storage import crypto
from fantasy_helper.storage.tables import PlatformCredentialRow

type Login = Platform | Service


def _row(session: Session, user_id: UUID, platform: Login) -> PlatformCredentialRow | None:
    return session.scalar(
        select(PlatformCredentialRow).where(
            PlatformCredentialRow.user_id == user_id,
            PlatformCredentialRow.platform == platform.value,
        )
    )


def has(session: Session, user_id: UUID, platform: Login) -> bool:
    return _row(session, user_id, platform) is not None


def _save(
    session: Session, user_id: UUID, platform: Login, data: dict[str, str], key: bytes
) -> None:
    ciphertext = crypto.encrypt(
        json.dumps(data).encode(), key=key, aad=crypto.credential_aad(user_id, platform)
    )
    row = _row(session, user_id, platform)
    if row is None:
        session.add(
            PlatformCredentialRow(
                id=uuid.uuid4(), user_id=user_id, platform=platform.value, ciphertext=ciphertext
            )
        )
    else:
        row.ciphertext = ciphertext
    session.flush()


def _load(session: Session, user_id: UUID, platform: Login, key: bytes) -> dict[str, str] | None:
    row = _row(session, user_id, platform)
    if row is None:
        return None
    data: dict[str, str] = json.loads(
        crypto.decrypt(row.ciphertext, key=key, aad=crypto.credential_aad(user_id, platform))
    )
    return data


def save_espn(session: Session, user_id: UUID, credentials: EspnCredentials, key: bytes) -> None:
    data = {
        "espn_s2": credentials.espn_s2.get_secret_value(),
        "swid": credentials.swid.get_secret_value(),
    }
    _save(session, user_id, Platform.ESPN, data, key)


def load_espn(session: Session, user_id: UUID, key: bytes) -> EspnCredentials | None:
    data = _load(session, user_id, Platform.ESPN, key)
    if data is None:
        return None
    return EspnCredentials(espn_s2=SecretStr(data["espn_s2"]), swid=SecretStr(data["swid"]))


def save_ratball(session: Session, user_id: UUID, refresh_token: SecretStr, key: bytes) -> None:
    data = {"refresh_token": refresh_token.get_secret_value()}
    _save(session, user_id, Service.RATBALL, data, key)


def load_ratball(session: Session, user_id: UUID, key: bytes) -> SecretStr | None:
    data = _load(session, user_id, Service.RATBALL, key)
    return None if data is None else SecretStr(data["refresh_token"])


def remove_ratball(session: Session, user_id: UUID) -> bool:
    """Forget the sign-in, which stops the daily save. False when there was none."""
    found = has(session, user_id, Service.RATBALL)
    session.execute(
        delete(PlatformCredentialRow).where(
            PlatformCredentialRow.user_id == user_id,
            PlatformCredentialRow.platform == Service.RATBALL.value,
        )
    )
    return found

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import SecretStr

from app.core.security import (
    ALGORITHM,
    ISSUER,
    SERVICE_AUDIENCE,
    USER_AUDIENCE,
    TokenError,
    create_service_token,
    create_user_token,
    decode_service_token,
    decode_user_token,
)
from app.core.settings import Settings
from tests.factories import ENGINEER

SECRET = "unit-test-secret-0123456789abcdefghij"


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, jwt_secret=SecretStr(SECRET), **overrides)  # pyright: ignore[reportCallIssue, reportArgumentType]


def test_user_token_roundtrip() -> None:
    settings = _settings()
    token = create_user_token(ENGINEER, settings)
    assert decode_user_token(token, settings) == ENGINEER
    claims = jwt.decode(token, SECRET, algorithms=[ALGORITHM], audience=USER_AUDIENCE)
    assert claims["iss"] == ISSUER
    assert claims["exp"] - claims["iat"] == settings.jwt_ttl_minutes * 60


def test_service_token_roundtrip_carries_run_id() -> None:
    settings = _settings()
    run_id = uuid.uuid4()
    token = create_service_token(ENGINEER, run_id, settings)
    identity = decode_service_token(token, settings)
    assert identity.ctx == ENGINEER
    assert identity.run_id == run_id
    claims = jwt.decode(token, SECRET, algorithms=[ALGORITHM], audience=SERVICE_AUDIENCE)
    assert claims["exp"] - claims["iat"] == settings.service_jwt_ttl_seconds


def test_audiences_are_not_interchangeable() -> None:
    settings = _settings()
    with pytest.raises(TokenError):
        decode_service_token(create_user_token(ENGINEER, settings), settings)
    with pytest.raises(TokenError):
        decode_user_token(create_service_token(ENGINEER, uuid.uuid4(), settings), settings)


def test_expired_tokens_are_rejected() -> None:
    with pytest.raises(TokenError):
        decode_user_token(create_user_token(ENGINEER, _settings(jwt_ttl_minutes=-1)), _settings())
    with pytest.raises(TokenError):
        decode_service_token(
            create_service_token(ENGINEER, uuid.uuid4(), _settings(service_jwt_ttl_seconds=-1)), _settings()
        )


def test_wrong_secret_and_garbage_are_rejected() -> None:
    token = create_user_token(ENGINEER, _settings())
    other = Settings(_env_file=None, jwt_secret=SecretStr("another-secret-0123456789abcdefghijklm"))  # pyright: ignore[reportCallIssue]
    with pytest.raises(TokenError):
        decode_user_token(token, other)
    with pytest.raises(TokenError):
        decode_user_token("not-a-jwt", _settings())
    with pytest.raises(TokenError):
        decode_user_token(token[:-2] + ("aa" if not token.endswith("aa") else "bb"), _settings())


def test_unsigned_and_other_algorithms_are_rejected() -> None:
    now = datetime.now(UTC)
    payload = {
        "sub": str(ENGINEER.user_id),
        "aud": USER_AUDIENCE,
        "iss": ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "username": "x",
        "role": "admin",
        "department": "it",
    }
    unsigned = jwt.encode(payload, key=None, algorithm="none")  # pyright: ignore[reportArgumentType]
    with pytest.raises(TokenError):
        decode_user_token(unsigned, _settings())
    hs512 = jwt.encode(payload, SECRET * 2, algorithm="HS512")
    with pytest.raises(TokenError):
        decode_user_token(hs512, _settings())


def test_missing_or_bad_claims_are_rejected() -> None:
    now = datetime.now(UTC)
    base = {"aud": USER_AUDIENCE, "iss": ISSUER, "iat": now, "exp": now + timedelta(minutes=5)}
    for payload in (
        {**base, "sub": str(uuid.uuid4()), "role": "engineer", "department": "x"},  # no username
        {**base, "sub": "not-a-uuid", "username": "x", "role": "engineer", "department": "x"},
        {**base, "sub": str(uuid.uuid4()), "username": "x", "role": "root", "department": "x"},
        {k: v for k, v in base.items() if k != "exp"} | {"sub": str(uuid.uuid4())},
    ):
        token = jwt.encode(payload, SECRET, algorithm=ALGORITHM)
        with pytest.raises(TokenError):
            decode_user_token(token, _settings())
    service = jwt.encode(
        {
            **base,
            "aud": SERVICE_AUDIENCE,
            "sub": str(uuid.uuid4()),
            "username": "x",
            "role": "hr",
            "department": "hr",
        },
        SECRET,
        algorithm=ALGORITHM,
    )
    with pytest.raises(TokenError):
        decode_service_token(service, _settings())  # no run_id


def test_service_token_without_approval_has_no_claim() -> None:
    settings = _settings()
    identity = decode_service_token(create_service_token(ENGINEER, uuid.uuid4(), settings), settings)
    assert identity.approved_tool is None
    assert identity.approval_id is None


def test_service_token_carries_approval_claim() -> None:
    settings = _settings()
    approval_id = uuid.uuid4()
    token = create_service_token(
        ENGINEER, uuid.uuid4(), settings, approved_tool="project.create_rfi", approval_id=approval_id
    )
    identity = decode_service_token(token, settings)
    assert identity.approved_tool == "project.create_rfi"
    assert identity.approval_id == approval_id


def test_service_token_approval_claim_must_be_complete() -> None:
    settings = _settings()
    with pytest.raises(ValueError):
        create_service_token(ENGINEER, uuid.uuid4(), settings, approved_tool="project.create_rfi")
    with pytest.raises(ValueError):
        create_service_token(ENGINEER, uuid.uuid4(), settings, approval_id=uuid.uuid4())
    # A hand-made token with half an approval claim is rejected.
    now = datetime.now(UTC)
    forged = jwt.encode(
        {
            "sub": str(ENGINEER.user_id),
            "username": ENGINEER.username,
            "role": ENGINEER.role,
            "department": ENGINEER.department_code,
            "run_id": str(uuid.uuid4()),
            "approved_tool": "project.create_rfi",
            "aud": SERVICE_AUDIENCE,
            "iss": ISSUER,
            "iat": now,
            "exp": now + timedelta(seconds=60),
        },
        SECRET,
        algorithm=ALGORITHM,
    )
    with pytest.raises(TokenError):
        decode_service_token(forged, settings)

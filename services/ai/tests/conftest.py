import json
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import JSON, CheckConstraint, MetaData, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.model_registry import load_metadata


@pytest.fixture
def ai_service_auth(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "ai-service-jwt.pem"
    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return {
        "service_jwt_identity": "ai",
        "service_jwt_issuer": "urn:lumi:service:ai",
        "service_jwt_key_id": "ai-test-key",
        "service_jwt_private_key_file": key_path,
        "service_jwt_issued_audiences": ["core", "document", "learning"],
        "service_jwt_issued_scopes": [
            "core:auth:introspect",
            "core:check_access",
            "document:rag_scope:read",
            "document:rag_scope:validate",
            "learning:assessment-policy:check",
        ],
    }


@pytest.fixture
def service_auth(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    identities = ("ai", "core", "document", "learning")
    keys: dict[str, tuple[str, str]] = {}
    trust: dict[str, dict[str, Any]] = {}
    for identity in identities:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        private_path = tmp_path / f"{identity}-private.pem"
        public_path = tmp_path / f"{identity}-public.pem"
        private_path.write_bytes(
            private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        public_path.write_bytes(
            private_key.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        issuer = f"https://test-issuer.lumi/{identity}"
        keys[identity] = (str(private_path), issuer)
        if identity != "ai":
            trust[f"{identity}-test-key"] = {
                "issuer": issuer,
                "subject": identity,
                "public_key_file": str(public_path),
                "audiences": ["ai"],
                "scopes": [
                    "ai:ingestion:submit",
                    "ai:ingestion:status",
                    "document:file:read",
                ],
            }

    def settings(**overrides):
        private_path, issuer = keys["ai"]
        values = {
            "service_jwt_identity": "ai",
            "service_jwt_issuer": issuer,
            "service_jwt_key_id": "ai-test-key",
            "service_jwt_private_key_file": private_path,
            "service_jwt_trusted_keys_json": json.dumps(trust),
        }
        values.update(overrides)
        return Settings(**values)

    def token(caller: str, scopes: set[str], *, audience: str = "ai") -> str:
        from lumi_service_auth import ServiceAuthConfig, issue_service_jwt

        private_path, issuer = keys[caller]
        config = ServiceAuthConfig(
            service_identity=caller,
            issuer=issuer,
            key_id=f"{caller}-test-key",
            private_key_file=private_path,
            trusted_keys_json=None,
            expected_audience=audience,
            issued_audiences=(audience,),
            issued_scopes=tuple(scopes),
        )
        return issue_service_jwt(config, audience=audience, scopes=scopes)

    return SimpleNamespace(settings=settings, token=token)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def create_sqlite_schema(engine) -> None:
    """Create an isolated copy of AI tables in SQLite without mutating Base.metadata."""
    clone = MetaData(schema=load_metadata().schema)
    for table in load_metadata().tables.values():
        copied = table.to_metadata(clone)
        for constraint in list(copied.constraints):
            if isinstance(constraint, CheckConstraint):
                sql = str(constraint.sqltext)
                if "~" in sql or "jsonb_typeof(" in sql:
                    copied.constraints.discard(constraint)
        for column in copied.columns:
            if isinstance(column.type, JSONB):
                column.type = JSON(none_as_null=column.type.none_as_null)
            if column.server_default is not None:
                default_sql = str(getattr(column.server_default, "arg", ""))
                if "::jsonb" in default_sql or "gen_random_uuid()" in default_sql:
                    column.server_default = None
        for index in copied.indexes:
            if "postgresql" in index.dialect_options:
                index.dialect_options["sqlite"]["where"] = index.dialect_options["postgresql"].get(
                    "where"
                )
    clone.create_all(engine)


@pytest.fixture
def sqlite_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'ai_unit.sqlite'}",
        connect_args={"check_same_thread": False},
        execution_options={"schema_translate_map": {"ai": None}},
    )
    create_sqlite_schema(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield SimpleNamespace(
            engine=engine,
            SessionLocal=session_local,
            ping=lambda: None,
            close=engine.dispose,
        )
    finally:
        engine.dispose()

from __future__ import annotations

import json
import logging
import threading
from functools import lru_cache
from typing import Generator

import chromadb
from fastapi import Depends, HTTPException, Request
from jose import JWTError, jwt
from sqlalchemy import create_engine, text as _text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from verdikt.core.config import AppConfig
from verdikt.core.user_models import AuthenticatedUser
from verdikt.storage.auth_orm import AuthBase, SiteSettingsRow, UserRow
from verdikt.storage.files import EncryptedStorageBackend, PlainStorageBackend, StorageBackend
from verdikt.storage.orm import Base

log = logging.getLogger(__name__)

# Per-user engine cache: user_id → Engine
_user_engines: dict[str, Engine] = {}

# Per-user migration state: present = all schema migrations applied this process lifetime
_migrations_complete: set[str] = set()

# Per-user locks for serialising engine creation and migration
_user_engine_locks: dict[str, threading.Lock] = {}
_user_engine_locks_lock = threading.Lock()

# Track which users have had their files migrated this process lifetime
_files_migrated: set[str] = set()

# Per-user ChromaDB client cache: user_id → ClientAPI
# Sharing one client per user avoids creating a new SQLite handle on every request.
_chroma_clients: dict[str, chromadb.ClientAPI] = {}
_chroma_clients_lock = threading.Lock()


def _get_engine_lock(user_id: str) -> threading.Lock:
    with _user_engine_locks_lock:
        if user_id not in _user_engine_locks:
            _user_engine_locks[user_id] = threading.Lock()
        return _user_engine_locks[user_id]


def _derive_file_key(db_key: str) -> bytes:
    """Derive a 32-byte AES key for file encryption from the user's db_key.

    Uses HKDF-SHA256 with a dedicated info tag so the file key is distinct
    from the SQLCipher database key even though both derive from the same secret.
    """
    import base64
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    raw = base64.b64decode(db_key)
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"verdikt-file-encryption-v1",
    ).derive(raw)


@lru_cache
def get_config() -> AppConfig:
    return AppConfig()


# ── Auth DB (plain SQLite, users table only) ────────────────────────────────

@lru_cache
def get_auth_engine() -> Engine:
    config = get_config()
    config.ensure_dirs()
    engine = create_engine(
        f"sqlite:///{config.auth_db_path}",
        connect_args={"check_same_thread": False},
    )
    AuthBase.metadata.create_all(engine)
    _migrate_auth_db(engine)
    return engine


def _migrate_auth_db(engine: Engine) -> None:
    with engine.connect() as conn:
        catalog_cols = {row[1] for row in conn.execute(_text("PRAGMA table_info(model_catalog)")).fetchall()}
        if "is_default" not in catalog_cols:
            conn.execute(_text("ALTER TABLE model_catalog ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0"))
            conn.commit()

        user_cols = {row[1] for row in conn.execute(_text("PRAGMA table_info(users)")).fetchall()}
        if "is_founding_admin" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN is_founding_admin INTEGER NOT NULL DEFAULT 0"))
            conn.commit()
        if "daily_token_grant" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN daily_token_grant INTEGER"))
            conn.commit()
        if "token_grant_expiry_days" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN token_grant_expiry_days INTEGER NOT NULL DEFAULT 7"))
            conn.commit()
        if "oauth_provider" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN oauth_provider TEXT"))
            conn.commit()
        if "oauth_provider_id" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN oauth_provider_id TEXT"))
            conn.commit()
        if "oauth_db_key_enc" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN oauth_db_key_enc TEXT"))
            conn.commit()
        if "email_confirmed" not in user_cols:
            # Existing users are treated as confirmed
            conn.execute(_text("ALTER TABLE users ADD COLUMN email_confirmed INTEGER NOT NULL DEFAULT 1"))
            conn.commit()
        if "force_password_change" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN force_password_change INTEGER NOT NULL DEFAULT 0"))
            conn.commit()
        if "storage_limit_bytes" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN storage_limit_bytes INTEGER"))
            conn.commit()

        # Re-read catalog_cols in case the table was just created (no migration needed then)
        catalog_cols = {row[1] for row in conn.execute(_text("PRAGMA table_info(model_catalog)")).fetchall()}
        if "input_cost_usd_per_mtok" not in catalog_cols:
            conn.execute(_text("ALTER TABLE model_catalog ADD COLUMN input_cost_usd_per_mtok REAL"))
            conn.commit()
        if "output_cost_usd_per_mtok" not in catalog_cols:
            conn.execute(_text("ALTER TABLE model_catalog ADD COLUMN output_cost_usd_per_mtok REAL"))
            conn.commit()
        if "privacy" not in catalog_cols:
            conn.execute(_text("ALTER TABLE model_catalog ADD COLUMN privacy TEXT"))
            conn.commit()
        if "single_image" not in catalog_cols:
            conn.execute(_text("ALTER TABLE model_catalog ADD COLUMN single_image INTEGER NOT NULL DEFAULT 0"))
            # Flag the known model now; others are detected on the next Ollama sync
            conn.execute(_text(
                "UPDATE model_catalog SET single_image = 1 WHERE source = 'ollama' AND id LIKE '%llama3.2-vision%'"
            ))
            conn.commit()
        if "venice_api_key_enc" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN venice_api_key_enc TEXT"))
            conn.commit()
        if "openrouter_api_key_enc" not in user_cols:
            conn.execute(_text("ALTER TABLE users ADD COLUMN openrouter_api_key_enc TEXT"))
            conn.commit()


def get_auth_session() -> Generator[Session, None, None]:
    with Session(get_auth_engine()) as session:
        yield session


# ── Per-user encrypted DB ───────────────────────────────────────────────────

def _make_user_engine(db_path: str, db_key: str) -> Engine:
    """Create a SQLite engine for a user.

    When db_key is non-empty, attempts SQLCipher encryption; falls back to plain
    SQLite if sqlcipher3 is not installed. When db_key is empty (VERDIKT_ENCRYPT_USER_DATA=false),
    always uses plain SQLite without any encryption layer.
    """
    if db_key:
        try:
            from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore

            def _creator():
                # check_same_thread must be passed directly — connect_args is ignored
                # when creator= is used, and sqlcipher3 enforces thread affinity at C level.
                conn = sqlcipher.connect(db_path, check_same_thread=False)
                conn.execute(f"PRAGMA key=\"{db_key}\"")
                # WAL mode: readers and writers don't block each other, eliminating the
                # lock contention caused by AI preview holding a read transaction during
                # the LLM call while the user submits a rating concurrently.
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=5000")
                return conn

            # Use plain sqlite:// dialect so SQLAlchemy doesn't inject its own PRAGMA key.
            # The creator= function overrides the connection path entirely.
            # NullPool: each Session gets a fresh connection; avoids StaticPool's single-connection
            # sharing which causes "Cannot operate on a closed database" under concurrent requests.
            return create_engine("sqlite:///:memory:", creator=_creator, poolclass=NullPool)
        except ImportError:
            log.warning("sqlcipher3 not installed — using plain SQLite (no encryption)")

    # Plain SQLite: either VERDIKT_ENCRYPT_USER_DATA=false or sqlcipher3 not installed
    from sqlalchemy import event as _sa_event
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )

    @_sa_event.listens_for(engine, "connect")
    def _set_wal(dbapi_conn, _conn_record):
        dbapi_conn.execute("PRAGMA journal_mode=WAL")
        dbapi_conn.execute("PRAGMA busy_timeout=5000")

    return engine


def rekey_user_db(user_id: str, old_key: str, new_key: str) -> None:
    """Re-encrypt a user's SQLCipher DB with a new key and invalidate the cached engine."""
    config = get_config()
    config.ensure_user_dirs(user_id)
    db_path = str(config.user_db_path(user_id))
    try:
        from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore
        conn = sqlcipher.connect(db_path, check_same_thread=False)
        conn.execute(f'PRAGMA key="{old_key}"')
        conn.execute(f'PRAGMA rekey="{new_key}"')
        conn.close()
    except ImportError:
        pass  # plain SQLite mode — no rekey needed
    _user_engines.pop(user_id, None)


def _get_user_storage_limit(user_id: str) -> int | None:
    """Return storage limit in bytes for a user (None = unlimited).

    Checks per-user override first, then site default (default_storage_limit_mb),
    then falls back to 10 MB.
    """
    with Session(get_auth_engine()) as s:
        user = s.get(UserRow, user_id)
        if user is None:
            return None
        if user.storage_limit_bytes is not None:
            return user.storage_limit_bytes
        row = s.get(SiteSettingsRow, "default_storage_limit_mb")
        if row and row.value:
            try:
                return int(row.value) * 1024 * 1024
            except ValueError:
                pass
        return 10 * 1024 * 1024  # hard-coded fallback: 10 MB


def get_user_engine(user: AuthenticatedUser) -> Engine:
    if user.id not in _user_engines:
        lock = _get_engine_lock(user.id)
        with lock:
            if user.id not in _user_engines:
                config = get_config()
                config.ensure_user_dirs(user.id)
                db_path = str(config.user_db_path(user.id))
                engine = _make_user_engine(db_path, user.db_key)
                Base.metadata.create_all(engine)
                _user_engines[user.id] = engine

    engine = _user_engines[user.id]

    if user.id not in _migrations_complete:
        lock = _get_engine_lock(user.id)
        with lock:
            if user.id not in _migrations_complete:
                try:
                    _migrate_user_db(engine)
                    _migrations_complete.add(user.id)
                except Exception as exc:
                    # DB may be locked by a long-running pipeline task. Migration is
                    # idempotent — it will be retried on the next request.
                    log.warning("Schema migration deferred for user %s (%s) — will retry", user.id, exc)

    return engine


def _migrate_user_db(engine: Engine) -> None:
    """Apply additive schema migrations to a per-user DB."""
    with engine.connect() as conn:
        existing = {row[1] for row in conn.execute(_text("PRAGMA table_info(material_items)"))}

        if "plugin_metadata_json" not in existing:
            conn.execute(_text("ALTER TABLE material_items ADD COLUMN plugin_metadata_json TEXT NOT NULL DEFAULT '{}'"))
            conn.commit()
            log.info("migration: added plugin_metadata_json column")

        def _rating_cols() -> set[str]:
            return {row[1] for row in conn.execute(_text("PRAGMA table_info(ratings)"))}

        if "is_ai" not in _rating_cols():
            conn.execute(_text("ALTER TABLE ratings ADD COLUMN is_ai BOOLEAN NOT NULL DEFAULT 0"))
            conn.commit()
            log.info("migration: added is_ai column to ratings")
        if "explanations" not in _rating_cols():
            conn.execute(_text("ALTER TABLE ratings ADD COLUMN explanations TEXT"))
            conn.commit()
            log.info("migration: added explanations column to ratings")

        def _project_cols() -> set[str]:
            return {row[1] for row in conn.execute(_text("PRAGMA table_info(projects)"))}

        if "min_profile_confidence" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN min_profile_confidence REAL NOT NULL DEFAULT 0.9"))
            conn.commit()
            log.info("migration: added min_profile_confidence to projects")
        if "llm_model" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN llm_model TEXT"))
            conn.commit()
            log.info("migration: added llm_model to projects")
        if "embedding_model" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN embedding_model TEXT"))
            conn.commit()
            log.info("migration: added embedding_model to projects")
        if "discovery_analysis_result" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN discovery_analysis_result TEXT"))
            conn.commit()
            log.info("migration: added discovery_analysis_result to projects")
        if "llm_key_source" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN llm_key_source TEXT"))
            conn.commit()
            log.info("migration: added llm_key_source to projects")
        if "embedding_key_source" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN embedding_key_source TEXT"))
            conn.commit()
            log.info("migration: added embedding_key_source to projects")
        if "judge_temperature" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN judge_temperature REAL"))
            conn.commit()
            log.info("migration: added judge_temperature to projects")
        if "crystallisation_passes" not in _project_cols():
            conn.execute(_text("ALTER TABLE projects ADD COLUMN crystallisation_passes INTEGER NOT NULL DEFAULT 1"))
            conn.commit()
            log.info("migration: added crystallisation_passes to projects")

        def _profile_cols() -> set[str]:
            return {row[1] for row in conn.execute(_text("PRAGMA table_info(preference_profiles)"))}

        if "confirmed_count" not in _profile_cols():
            conn.execute(_text("ALTER TABLE preference_profiles ADD COLUMN confirmed_count INTEGER NOT NULL DEFAULT 0"))
            conn.commit()
            log.info("migration: added confirmed_count to preference_profiles")
        if "score_sum" not in _profile_cols():
            conn.execute(_text("ALTER TABLE preference_profiles ADD COLUMN score_sum REAL NOT NULL DEFAULT 0.0"))
            conn.commit()
            log.info("migration: added score_sum to preference_profiles")

        if "content_is_remote" not in existing:
            conn.execute(_text("ALTER TABLE material_items ADD COLUMN content_is_remote BOOLEAN NOT NULL DEFAULT 0"))
            conn.commit()
            log.info("migration: added content_is_remote to material_items")

        chunk_cols = {row[1] for row in conn.execute(_text("PRAGMA table_info(chunks)"))}
        if "description" not in chunk_cols:
            conn.execute(_text("ALTER TABLE chunks ADD COLUMN description TEXT"))
            conn.commit()
            log.info("migration: added description to chunks")

        existing_indexes = {row[1] for row in conn.execute(_text("PRAGMA index_list(chunks)"))}
        if "ix_chunks_project_cluster" not in existing_indexes:
            conn.execute(_text("CREATE INDEX IF NOT EXISTS ix_chunks_project_cluster ON chunks (project_id, cluster_id)"))
            conn.commit()
            log.info("migration: created ix_chunks_project_cluster index")

        existing_rating_indexes = {row[1] for row in conn.execute(_text("PRAGMA index_list(ratings)"))}
        if "ix_ratings_chunk_project_ai_skipped" not in existing_rating_indexes:
            conn.execute(_text("CREATE INDEX IF NOT EXISTS ix_ratings_chunk_project_ai_skipped ON ratings (chunk_id, project_id, is_ai, skipped)"))
            conn.commit()
            log.info("migration: created ix_ratings_chunk_project_ai_skipped index")

        if "work_id" in existing:
            rows = conn.execute(_text(
                "SELECT id, work_id, plugin_metadata_json FROM material_items "
                "WHERE work_id IS NOT NULL AND plugin_metadata_json = '{}'"
            )).fetchall()
            if rows:
                for row_id, work_id, _ in rows:
                    conn.execute(_text(
                        "UPDATE material_items SET plugin_metadata_json = :meta WHERE id = :id"
                    ), {"meta": json.dumps({"work_id": work_id}), "id": row_id})
                conn.commit()
                log.info("migration: backfilled work_id into plugin_metadata_json for %d rows", len(rows))


# ── Auth dependency ─────────────────────────────────────────────────────────

def get_current_user(request: Request) -> AuthenticatedUser:
    config = get_config()
    token = request.cookies.get("verdikt_token")
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, config.jwt_secret, algorithms=["HS256"])
        user_id: str = payload["sub"]
        db_key: str = payload.get("key", "")
        is_admin: bool = payload.get("admin", False)
        email: str = payload.get("email", "")
    except (JWTError, KeyError):
        raise HTTPException(status_code=401, detail="Invalid token")

    with Session(get_auth_engine()) as s:
        row = s.get(UserRow, user_id)
        if row is None or row.is_blocked:
            raise HTTPException(status_code=403, detail="Account blocked")

    return AuthenticatedUser(id=user_id, email=email, is_admin=is_admin, db_key=db_key)


def require_admin(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin required")
    return user


# ── Session / storage dependencies (user-scoped) ───────────────────────────

def get_session(
    user: AuthenticatedUser = Depends(get_current_user),
) -> Generator[Session, None, None]:
    engine = get_user_engine(user)
    with Session(engine) as session:
        yield session


def get_cached_chroma_client(user_id: str) -> chromadb.ClientAPI:
    """Return the cached ChromaDB client for user_id, creating it on first call.

    Call this directly from background threads (no FastAPI context needed).
    """
    with _chroma_clients_lock:
        if user_id not in _chroma_clients:
            config = get_config()
            _chroma_clients[user_id] = chromadb.PersistentClient(
                path=str(config.user_chroma_path(user_id))
            )
        return _chroma_clients[user_id]


def get_chroma_client(
    user: AuthenticatedUser = Depends(get_current_user),
) -> chromadb.ClientAPI:
    return get_cached_chroma_client(user.id)


def get_storage(
    user: AuthenticatedUser = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> Generator[StorageBackend, None, None]:
    config = get_config()
    storage_limit = _get_user_storage_limit(user.id)
    if not config.encrypt_user_data:
        backend: StorageBackend = PlainStorageBackend(
            config.user_files_path(user.id), storage_limit_bytes=storage_limit
        )
    else:
        key = _derive_file_key(user.db_key)
        backend = EncryptedStorageBackend(
            config.user_files_path(user.id), key, session, storage_limit_bytes=storage_limit
        )
        if user.id not in _files_migrated:
            _files_migrated.add(user.id)
            n = backend.migrate_plaintext_files()
            if n:
                log.info("migrated %d plaintext file(s) to encrypted storage for user %s", n, user.id)
    try:
        yield backend
    finally:
        backend.cleanup()

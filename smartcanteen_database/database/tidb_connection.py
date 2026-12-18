"""
Secure TiDB Cloud Serverless connection, TLS verification, transaction management,
and health-check module for SmartCanteen.

Run directly to verify connectivity:
    python -m database.tidb_connection
"""

from __future__ import annotations

import os
import secrets
import socket
import ssl
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import certifi
import pymysql
import pymysql.cursors
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"

# Load local .env if present without overriding explicit process environment variables.
if DEFAULT_ENV_PATH.exists():
    load_dotenv(DEFAULT_ENV_PATH, override=False)

# MySQL / TiDB transient conflict error codes safe to retry at transaction start
TIDB_RETRYABLE_ERRNOS = frozenset({1205, 1213, 8022, 8028, 9007})

_UNSET = object()


class TiDBConnectionError(RuntimeError):
    """Raised when TiDB Cloud configuration, TLS, or connectivity verification fails."""


@dataclass(frozen=True)
class TiDBConfig:
    """Environment-sourced TiDB Cloud connection configuration (password redacted)."""

    host: str
    port: int
    user: str
    password: str = field(repr=False)
    database: str
    ssl_ca: str
    connect_timeout_sec: int = 10
    read_timeout_sec: int = 30
    write_timeout_sec: int = 30

    def sanitized_dict(self) -> dict[str, Any]:
        """Return safe diagnostics without ever exposing the password."""
        return {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "database": self.database,
            "ssl_ca": self.ssl_ca,
            "connect_timeout_sec": self.connect_timeout_sec,
            "read_timeout_sec": self.read_timeout_sec,
            "write_timeout_sec": self.write_timeout_sec,
        }


def _resolve_ssl_ca(raw_ca: str | None) -> str:
    """Resolve and validate the CA bundle path required for TLS verification."""
    ca_path = (raw_ca or "").strip() or certifi.where()
    resolved = Path(ca_path)
    if not resolved.is_file():
        raise TiDBConnectionError(
            f"TIDB_SSL_CA file does not exist or is not a regular file: {ca_path}"
        )
    return str(resolved)


def load_tidb_config(
    database_override: str | None = None,
    require_database: bool = True,
) -> TiDBConfig:
    """Load and validate TiDB Cloud configuration from environment variables."""
    if DEFAULT_ENV_PATH.exists():
        load_dotenv(DEFAULT_ENV_PATH, override=False)

    host = (os.environ.get("TIDB_HOST") or "").strip()
    port_raw = (os.environ.get("TIDB_PORT") or "").strip()
    user = (os.environ.get("TIDB_USER") or "").strip()
    password = os.environ.get("TIDB_PASSWORD") or ""
    database = (
        database_override
        if database_override is not None
        else (os.environ.get("TIDB_DATABASE") or "smartcanteen").strip()
    )
    ssl_ca = _resolve_ssl_ca(os.environ.get("TIDB_SSL_CA"))

    missing: list[str] = []
    if not host:
        missing.append("TIDB_HOST")
    if not port_raw:
        missing.append("TIDB_PORT")
    if not user:
        missing.append("TIDB_USER")
    if not password:
        missing.append("TIDB_PASSWORD")
    if require_database and not database:
        missing.append("TIDB_DATABASE")

    if missing:
        raise TiDBConnectionError(
            f"Missing required TiDB environment variable(s): {', '.join(missing)}"
        )

    try:
        port = int(port_raw)
        if not (1 <= port <= 65535):
            raise ValueError("port out of range")
    except ValueError as exc:
        raise TiDBConnectionError(f"Invalid TIDB_PORT value: {port_raw!r}") from exc

    connect_timeout = int(os.environ.get("TIDB_CONNECT_TIMEOUT", "10"))
    read_timeout = int(os.environ.get("TIDB_READ_TIMEOUT", "30"))
    write_timeout = int(os.environ.get("TIDB_WRITE_TIMEOUT", "30"))

    return TiDBConfig(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        ssl_ca=ssl_ca,
        connect_timeout_sec=connect_timeout,
        read_timeout_sec=read_timeout,
        write_timeout_sec=write_timeout,
    )


def build_ssl_context(ssl_ca: str) -> ssl.SSLContext:
    """Create a strict TLS context verifying both certificate chain and hostname."""
    ca_file = Path(ssl_ca)
    if not ca_file.is_file():
        raise TiDBConnectionError(f"TLS CA bundle not found: {ssl_ca}")
    ctx = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH, cafile=str(ca_file))
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _configure_session(conn: pymysql.connections.Connection) -> None:
    """Apply UTC timezone, strict SQL mode, and verify foreign key support."""
    with conn.cursor() as cur:
        cur.execute("SET SESSION time_zone = '+00:00'")
        cur.execute(
            "SET SESSION sql_mode = "
            "'ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,"
            "NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION'"
        )
        try:
            cur.execute("SET SESSION tidb_enable_foreign_key = ON")
        except pymysql.MySQLError:
            # Some cluster versions enable foreign keys globally or disallow session change
            pass
    # Keep connection in autocommit=True outside explicit transactions (matches SQLite isolation_level=None)
    conn.rollback()
    conn.autocommit(True)


def get_tidb_connection(
    database: Any = _UNSET,
    config: TiDBConfig | None = None,
) -> pymysql.connections.Connection:
    """
    Open a TLS-verified PyMySQL connection to TiDB Cloud Serverless.

    Pass `database=None` only for cluster-level inspection before target schema creation.
    """
    cfg = config or load_tidb_config(
        database_override=None if database is _UNSET else (database or ""),
        require_database=(database is _UNSET or bool(database)),
    )
    target_db = cfg.database if database is _UNSET else database
    ssl_ctx = build_ssl_context(cfg.ssl_ca)

    try:
        conn = pymysql.connect(
            host=cfg.host,
            port=cfg.port,
            user=cfg.user,
            password=cfg.password,
            database=target_db or None,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            connect_timeout=cfg.connect_timeout_sec,
            read_timeout=cfg.read_timeout_sec,
            write_timeout=cfg.write_timeout_sec,
            ssl=ssl_ctx,
        )
    except pymysql.MySQLError as exc:
        errno = exc.args[0] if exc.args else None
        raise TiDBConnectionError(
            f"Failed to connect to TiDB Cloud at {cfg.host}:{cfg.port} "
            f"(database={target_db!r}, errno={errno})."
        ) from exc

    try:
        _configure_session(conn)
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def managed_tidb_connection(
    database: Any = _UNSET,
    config: TiDBConfig | None = None,
) -> Iterator[pymysql.connections.Connection]:
    """Context manager that opens, safely rolls back on error, and closes a TiDB connection."""
    conn = get_tidb_connection(database=database, config=config)
    try:
        yield conn
    except Exception:
        try:
            if conn.open:
                conn.rollback()
        except pymysql.MySQLError:
            pass
        raise
    finally:
        try:
            if conn.open:
                conn.close()
        except pymysql.MySQLError:
            pass


def _in_transaction(conn: pymysql.connections.Connection) -> bool:
    """Return True if the PyMySQL connection currently has an active transaction."""
    # PyMySQL exposes server_status bit 0x0001 (SERVER_STATUS_IN_TRANS) via _sock/server_status
    status = getattr(conn, "server_status", 0)
    return bool(status & 1) or bool(getattr(conn, "_smartcanteen_txn_depth", 0) > 0)


@contextmanager
def tidb_transaction(
    conn: pymysql.connections.Connection,
) -> Iterator[pymysql.connections.Connection]:
    """
    Explicit ACID transaction context manager for TiDB Cloud.

    Supports nested calls on the same connection via depth tracking (and SAVEPOINT when
    supported, otherwise joining the outer transaction atomically) and rolls back on failure.
    """
    depth = int(getattr(conn, "_smartcanteen_txn_depth", 0))
    if depth > 0:
        sp_name = f"sp_tidb_{depth}_{secrets.token_hex(3)}"
        used_savepoint = False
        try:
            with conn.cursor() as cur:
                cur.execute(f"SAVEPOINT {sp_name}")
            used_savepoint = True
        except pymysql.MySQLError:
            # Fallback: participate directly in outer transaction if savepoints are disabled
            used_savepoint = False

        setattr(conn, "_smartcanteen_txn_depth", depth + 1)
        try:
            yield conn
            if used_savepoint:
                with conn.cursor() as cur:
                    cur.execute(f"RELEASE SAVEPOINT {sp_name}")
        except Exception:
            if used_savepoint:
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                        cur.execute(f"RELEASE SAVEPOINT {sp_name}")
                except pymysql.MySQLError:
                    pass
            raise
        finally:
            setattr(conn, "_smartcanteen_txn_depth", depth)
        return

    conn.autocommit(False)
    with conn.cursor() as cur:
        cur.execute("START TRANSACTION")
    setattr(conn, "_smartcanteen_txn_depth", 1)
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except pymysql.MySQLError:
            pass
        raise
    finally:
        setattr(conn, "_smartcanteen_txn_depth", 0)
        try:
            if conn.open:
                conn.autocommit(True)
        except pymysql.MySQLError:
            pass


def is_retryable_tidb_error(exc: BaseException) -> bool:
    """Return True if a PyMySQL error is a transient TiDB lock/write-conflict error."""
    if not isinstance(exc, pymysql.MySQLError):
        return False
    errno = exc.args[0] if exc.args else None
    if errno in TIDB_RETRYABLE_ERRNOS:
        return True
    msg = str(exc).lower()
    return "write conflict" in msg or "deadlock" in msg or "try again" in msg


def run_with_tidb_retry(
    fn: Any,
    max_retries: int = 8,
    base_backoff_sec: float = 0.015,
) -> Any:
    """Retry a full transaction callback on transient TiDB optimistic/pessimistic conflicts."""
    attempt = 0
    while True:
        try:
            return fn()
        except pymysql.MySQLError as exc:
            if is_retryable_tidb_error(exc) and attempt < max_retries:
                delay = base_backoff_sec * (2 ** attempt) + secrets.randbelow(15) * 0.001
                time.sleep(delay)
                attempt += 1
                continue
            raise


def check_tidb_health(conn: pymysql.connections.Connection) -> dict[str, Any]:
    """Run a non-destructive TiDB health check returning server version, DB, TLS, and FK status."""
    with conn.cursor() as cur:
        cur.execute("SELECT 1 AS ok")
        ping_row = cur.fetchone()
        cur.execute("SELECT VERSION() AS version, DATABASE() AS current_db, CURRENT_USER() AS current_user_name")
        meta = cur.fetchone()
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        ssl_row = cur.fetchone()
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_version'")
        ssl_ver_row = cur.fetchone()
        fk_enabled: bool | None = None
        try:
            cur.execute("SELECT @@SESSION.foreign_key_checks AS fk")
            fk_row = cur.fetchone()
            if fk_row is not None and fk_row["fk"] is not None:
                fk_enabled = bool(int(fk_row["fk"]))
            if fk_enabled:
                cur.execute("SHOW VARIABLES LIKE 'tidb_enable_foreign_key'")
                tidb_fk = cur.fetchone()
                if tidb_fk is not None:
                    fk_enabled = str(tidb_fk["Value"]).upper() in ("ON", "1", "TRUE")
        except pymysql.MySQLError:
            fk_enabled = None

    return {
        "ok": bool(ping_row and ping_row["ok"] == 1),
        "version": meta["version"] if meta else None,
        "database": meta["current_db"] if meta else None,
        "current_user": meta["current_user_name"] if meta else None,
        "ssl_cipher": ssl_row["Value"] if ssl_row else None,
        "ssl_version": ssl_ver_row["Value"] if ssl_ver_row else None,
        "foreign_keys_enabled": fk_enabled,
    }


def _probe_dns_and_tcp(cfg: TiDBConfig) -> dict[str, Any]:
    """Verify DNS resolution and TCP reachability to the TiDB Cloud endpoint."""
    t0 = time.perf_counter()
    addr_info = socket.getaddrinfo(cfg.host, cfg.port, type=socket.SOCK_STREAM)
    resolved_ips = sorted({item[4][0] for item in addr_info})
    t_dns = time.perf_counter()

    with socket.create_connection((cfg.host, cfg.port), timeout=cfg.connect_timeout_sec):
        t_tcp = time.perf_counter()

    return {
        "resolved_ips": resolved_ips,
        "dns_ms": round((t_dns - t0) * 1000.0, 2),
        "tcp_ms": round((t_tcp - t_dns) * 1000.0, 2),
    }


def _extract_tls_peer_info(conn: pymysql.connections.Connection) -> dict[str, Any]:
    """Inspect verified TLS peer certificate and cipher from an open PyMySQL connection."""
    sock = getattr(conn, "_sock", None)
    if not isinstance(sock, ssl.SSLSocket):
        return {"tls_active": False}
    cert = sock.getpeercert() or {}
    subject = dict(x[0] for x in cert.get("subject", ()))
    issuer = dict(x[0] for x in cert.get("issuer", ()))
    cipher = sock.cipher()
    return {
        "tls_active": True,
        "tls_version": sock.version(),
        "cipher": cipher[0] if cipher else None,
        "cert_cn": subject.get("commonName"),
        "cert_issuer_cn": issuer.get("commonName"),
    }


def verify_connection_cli() -> int:
    """Execute full TiDB Cloud connectivity verification without printing secrets."""
    print("=== SmartCanteen TiDB Cloud Connection Verification ===")
    try:
        cfg = load_tidb_config()
    except TiDBConnectionError as exc:
        print(f"[FAIL] Configuration: {exc}")
        return 1

    print(
        f"[INFO] Host={cfg.host}:{cfg.port}, User={cfg.user}, "
        f"TargetDB={cfg.database}, SSL_CA={cfg.ssl_ca}"
    )

    # 1. DNS/TCP reachability
    try:
        net = _probe_dns_and_tcp(cfg)
        print(
            f"[PASS] DNS/TCP reachable ({len(net['resolved_ips'])} IP(s), "
            f"dns={net['dns_ms']}ms, tcp={net['tcp_ms']}ms)"
        )
    except Exception as exc:
        print(f"[FAIL] DNS/TCP reachability failed: {exc}")
        return 1

    # 2 & 3. TLS handshake + Authentication + Cluster Inspection
    try:
        with managed_tidb_connection(database=None, config=cfg) as cluster_conn:
            tls_info = _extract_tls_peer_info(cluster_conn)
            if not tls_info.get("tls_active"):
                print("[FAIL] Connection is not encrypted with TLS.")
                return 1
            with cluster_conn.cursor() as cur:
                cur.execute("SELECT VERSION() AS version")
                ver_row = cur.fetchone()
                cur.execute("SHOW DATABASES")
                dbs = [row["Database"] for row in cur.fetchall()]
        print(
            f"[PASS] TLS verified (version={tls_info['tls_version']}, cipher={tls_info['cipher']}, "
            f"cn={tls_info['cert_cn']}, issuer={tls_info['cert_issuer_cn']})"
        )
        print(f"[PASS] Authentication succeeded (VERSION={ver_row['version']})")
        print(f"[INFO] Existing databases on cluster: {dbs}")
    except Exception as exc:
        print(f"[FAIL] TLS/Authentication failed: {exc}")
        return 1

    # 4, 5, 6. Target Database Selection & Health Check
    if cfg.database not in dbs:
        print(
            f"[WARN] Target database '{cfg.database}' does not exist yet on the cluster "
            f"(no CREATE/DROP executed automatically). Create '{cfg.database}' after inspection/approval."
        )
        return 2

    try:
        with managed_tidb_connection(database=cfg.database, config=cfg) as conn:
            health = check_tidb_health(conn)
            print(f"[PASS] Database selection: DATABASE()={health['database']}")
            print(f"[PASS] SELECT VERSION()={health['version']}")
            print(
                f"[PASS] Session TLS={health['ssl_version']} ({health['ssl_cipher']}), "
                f"foreign_keys_enabled={health['foreign_keys_enabled']}"
            )

            with conn.cursor() as cur:
                cur.execute("SHOW TABLES")
                existing_tables = [list(r.values())[0] for r in cur.fetchall()]
            print(f"[INFO] Existing tables in '{cfg.database}': {len(existing_tables)} -> {existing_tables}")

            # 7. Read/write/rollback test in an ephemeral temporary table
            temp_table = f"_tmp_conn_verify_{secrets.token_hex(4)}"
            with conn.cursor() as cur:
                cur.execute(
                    f"CREATE TEMPORARY TABLE `{temp_table}` ("
                    "id INT PRIMARY KEY, note VARCHAR(64) NOT NULL)"
                )
            try:
                with conn.cursor() as cur:
                    cur.execute("START TRANSACTION")
                    cur.execute(
                        f"INSERT INTO `{temp_table}` (id, note) VALUES (%s, %s)",
                        (1, "tidb_rw_rollback_probe"),
                    )
                    cur.execute(f"SELECT id, note FROM `{temp_table}` WHERE id = %s", (1,))
                    inserted = cur.fetchone()
                    conn.rollback()
                    cur.execute(f"SELECT COUNT(*) AS cnt FROM `{temp_table}`")
                    after_rb = cur.fetchone()
            finally:
                with conn.cursor() as cur:
                    cur.execute(f"DROP TEMPORARY TABLE IF EXISTS `{temp_table}`")

            if inserted and inserted["note"] == "tidb_rw_rollback_probe" and after_rb["cnt"] == 0:
                print("[PASS] Temporary table read/write/rollback verification succeeded.")
            else:
                print(f"[FAIL] Temporary table rollback check unexpected result: inserted={inserted}, after_rb={after_rb}")
                return 1
    except Exception as exc:
        print(f"[FAIL] Target database verification failed: {exc}")
        return 1

    print("[PASS] All TiDB Cloud connectivity checks succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(verify_connection_cli())

import json
import logging
import os
import re
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

from default_prompts import SQL_SYSTEM_PROMPT
from gemini_client import generate_embedding, generate_text

logger = logging.getLogger("incident_backend.database")

ALLOWED_STATES = {"Open", "In Progress", "Pending", "Closed"}
CRITICALITY_LABELS = {1: "Critical", 2: "High", 3: "Medium", 4: "Very Low"}
MUTABLE_FIELDS = {
    "state",
    "criticality",
    "assignment_group",
    "assigned_to",
    "resolution",
    "root_cause_analysis",
    "short_description",
}
SNAPSHOT_COLUMNS = (
    "incident_id, state, criticality, criticality_description, "
    "assignment_group, assigned_to, resolution, root_cause_analysis, "
    "short_description, closed_at, closed_by"
)

_DB_POOL: Optional[ThreadedConnectionPool] = None


def get_db_config() -> Dict[str, Any]:
    """Return PostgreSQL connection parameters loaded from environment variables."""
    return {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "5432")),
        "database": os.getenv("DB_NAME", "incident_db"),
        "user": os.getenv("DB_USER", "postgres"),
        "password": os.getenv("DB_PASS", "postgres123"),
    }


def _get_pool() -> ThreadedConnectionPool:
    """Lazily initialize a thread-safe PostgreSQL connection pool for low-latency tool calls."""
    global _DB_POOL
    if _DB_POOL is None or _DB_POOL.closed:
        _DB_POOL = ThreadedConnectionPool(minconn=1, maxconn=12, **get_db_config())
    return _DB_POOL


@contextmanager
def get_connection():
    """Borrow a pooled PostgreSQL connection and return it cleanly after use."""
    pool = _get_pool()
    conn = pool.getconn()
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def ensure_schema() -> None:
    """Idempotently ensure pgvector and SwarmOps tables (kb_chunks, incident_audit) exist."""
    ddl = """
    CREATE EXTENSION IF NOT EXISTS vector;
    CREATE SCHEMA IF NOT EXISTS identity;
    CREATE SCHEMA IF NOT EXISTS conversation;
    CREATE SCHEMA IF NOT EXISTS incident;

    CREATE TABLE IF NOT EXISTS incident.kb_chunks (
        chunk_id BIGSERIAL PRIMARY KEY,
        source_type VARCHAR(30) NOT NULL,
        source_id VARCHAR(60) NOT NULL,
        title TEXT NOT NULL,
        chunk_text TEXT NOT NULL,
        metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
        embedding VECTOR(768),
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT chk_kb_source_type CHECK (source_type IN ('SOP', 'INCIDENT')),
        CONSTRAINT uq_kb_source_chunk UNIQUE (source_type, source_id)
    );
    CREATE INDEX IF NOT EXISTS idx_kb_chunks_source_type ON incident.kb_chunks(source_type);
    CREATE INDEX IF NOT EXISTS idx_kb_chunks_source_id ON incident.kb_chunks(source_id);

    CREATE TABLE IF NOT EXISTS incident.incident_audit (
        audit_id BIGSERIAL PRIMARY KEY,
        incident_id VARCHAR(30) NOT NULL,
        action VARCHAR(30) NOT NULL,
        actor VARCHAR(100) NOT NULL,
        reason TEXT,
        before_data JSONB NOT NULL,
        after_data JSONB NOT NULL,
        rolled_back BOOLEAN NOT NULL DEFAULT FALSE,
        rollback_of_id BIGINT REFERENCES incident.incident_audit(audit_id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT chk_audit_action CHECK (action IN ('UPDATE', 'ROLLBACK'))
    );
    CREATE INDEX IF NOT EXISTS idx_audit_incident_id ON incident.incident_audit(incident_id);
    CREATE INDEX IF NOT EXISTS idx_audit_created_at ON incident.incident_audit(created_at DESC);
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(ddl)
        conn.commit()
    logger.info("Verified PostgreSQL + pgvector schema (kb_chunks, incident_audit ready)")


def _serialize_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Convert a database dict row into JSON-safe types, stripping raw embedding vectors."""
    out: Dict[str, Any] = {}
    for k, v in row.items():
        if k == "embedding":
            continue
        out[k] = v.isoformat() if hasattr(v, "isoformat") else v
    return out


class SQLInterface:
    """Converts natural language incident questions into validated read-only PostgreSQL SELECT queries."""

    FORBIDDEN_KEYWORDS = re.compile(
        r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|EXECUTE)\b",
        re.IGNORECASE,
    )

    def generate_sql(self, question: str) -> str:
        """Use Vertex AI Gemini to synthesize a PostgreSQL SELECT statement for the question."""
        prompt = f"{SQL_SYSTEM_PROMPT}\n\nUser Question: {question}\nSQL Query:"
        raw_response = generate_text(prompt, temperature=0.0, max_output_tokens=350)
        match = re.search(r"```sql\s*(.*?)\s*```", raw_response, re.DOTALL | re.IGNORECASE)
        sql = match.group(1).strip() if match else raw_response.strip()
        return sql.strip("`").strip()

    def _validate_readonly_sql(self, sql: str) -> str:
        """Enforce single-statement SELECT-only execution to block destructive SQL."""
        cleaned = sql.strip().rstrip(";").strip()
        if not cleaned.lower().startswith("select"):
            raise ValueError("Only SELECT queries are permitted.")
        if ";" in cleaned:
            raise ValueError("Multiple SQL statements are not permitted.")
        if self.FORBIDDEN_KEYWORDS.search(cleaned):
            raise ValueError("Mutating or DDL SQL keywords are forbidden.")
        return cleaned

    def sql_assistent(self, question: str, limit: int = 15) -> List[Dict[str, Any]]:
        """Generate, validate, and execute a read-only SQL query against incident.incidents."""
        sql = self.generate_sql(question)
        logger.info(f"Generated SQL (Gemini): {sql}")

        try:
            safe_sql = self._validate_readonly_sql(sql)
        except ValueError as ve:
            logger.warning(f"Blocked unsafe SQL: {ve} | SQL={sql}")
            return []

        with get_connection() as conn:
            try:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(safe_sql)
                    rows = cur.fetchmany(limit)
                    return [_serialize_row(dict(r)) for r in rows]
            except Exception as e:
                logger.error(f"Database error executing SQL: {e}")
                return []


class VectorInterface:
    """Performs 768-dim semantic search across SRE SOPs and historical incidents via pgvector."""

    def search_kb_chunks(
        self,
        query: str,
        top_k: int = 5,
        similarity_threshold: float = 0.40,
        source_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Embed the query via gemini-embedding-001 (768d) and rank matching chunks in incident.kb_chunks."""
        query_embedding = generate_embedding(query, task_type="RETRIEVAL_QUERY")

        base_sql = """
            SELECT
                chunk_id,
                source_type,
                source_id,
                title,
                chunk_text,
                metadata,
                1 - (embedding <=> %s::vector) AS similarity
            FROM incident.kb_chunks
            WHERE embedding IS NOT NULL {type_filter}
            ORDER BY embedding <=> %s::vector
            LIMIT %s;
        """

        try:
            with get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    if source_type in ("SOP", "INCIDENT"):
                        cur.execute(
                            base_sql.format(type_filter="AND source_type = %s"),
                            (query_embedding, source_type, query_embedding, top_k),
                        )
                    else:
                        cur.execute(
                            base_sql.format(type_filter=""),
                            (query_embedding, query_embedding, top_k),
                        )
                    rows = cur.fetchall()
        except psycopg2.Error as e:
            logger.error(f"Database query failed during KB chunk search: {e}")
            return []

        results = []
        for r in rows:
            sim = max(0.0, min(1.0, float(r["similarity"])))
            if sim >= similarity_threshold:
                results.append(
                    {
                        "chunk_id": r["chunk_id"],
                        "source_type": r["source_type"],
                        "source_id": r["source_id"],
                        "title": r["title"],
                        "chunk_text": r["chunk_text"],
                        "metadata": r["metadata"] or {},
                        "similarity": round(sim, 4),
                    }
                )
        return results


class ConversationInterface:
    """Persists and retrieves per-user chat messages in conversation.messages."""

    def save_message(self, user_id: int, role: str, content: str) -> None:
        """Save a user or assistant turn, creating a fallback user record if absent."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT user_id FROM identity.users WHERE user_id = %s;", (user_id,))
                if not cursor.fetchone():
                    cursor.execute(
                        "INSERT INTO identity.users (user_id, user_name, user_role) VALUES (%s, %s, %s);",
                        (user_id, f"User_{user_id}", "User"),
                    )
                cursor.execute(
                    "INSERT INTO conversation.messages (user_id, role, content) VALUES (%s, %s, %s);",
                    (user_id, role, content),
                )
            conn.commit()

    def get_last_messages(self, user_id: int, limit: int = 5) -> List[Dict[str, Any]]:
        """Fetch the most recent N messages in chronological order."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT role, content, created_at
                    FROM conversation.messages
                    WHERE user_id = %s
                    ORDER BY created_at DESC, message_id DESC
                    LIMIT %s
                    """,
                    (user_id, limit),
                )
                rows = cursor.fetchall()
                rows.reverse()
                return [
                    {"role": row[0], "content": row[1], "created_at": str(row[2])}
                    for row in rows
                ]

    def clear_history(self, user_id: int) -> bool:
        """Delete all saved conversation history for a user."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM conversation.messages WHERE user_id = %s;", (user_id,))
            conn.commit()
            return True


class UserInterface:
    """Handles user registration and authentication in identity.users."""

    def insert_user(self, user_name: str, user_role: str, password: str) -> Dict[str, Any]:
        """Create a new user account and return its public profile fields."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO identity.users (user_name, user_role, password)
                    VALUES (%s, %s, %s)
                    RETURNING user_id, user_name, user_role, created_at;
                    """,
                    (user_name, user_role, password),
                )
                created_user = cursor.fetchone()
            conn.commit()
            return {
                "user_id": created_user[0],
                "user_name": created_user[1],
                "user_role": created_user[2],
                "created_at": str(created_user[3]),
            }

    def authenticate_user(self, user_name: str, password: str) -> Optional[Dict[str, Any]]:
        """Verify username and password, returning user metadata on match."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT user_id, user_name, user_role, created_at, password
                    FROM identity.users
                    WHERE LOWER(user_name) = LOWER(%s)
                    """,
                    (user_name,),
                )
                user = cursor.fetchone()
                if user and (len(user) <= 4 or user[4] == password or not user[4]):
                    return {
                        "user_id": user[0],
                        "user_name": user[1],
                        "user_role": user[2],
                        "created_at": str(user[3]),
                    }
                return None


class IncidentInterface:
    """Provides dashboard KPI statistics and ticket lookup queries on incident.incidents."""

    def get_stats(self) -> Dict[str, int]:
        """Return total and state-wise counts (Open, In Progress, Pending, Closed)."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        COUNT(*) as total,
                        COUNT(*) FILTER (WHERE LOWER(state) = 'open') as open_count,
                        COUNT(*) FILTER (WHERE LOWER(state) = 'in progress') as in_progress_count,
                        COUNT(*) FILTER (WHERE LOWER(state) = 'pending') as pending_count,
                        COUNT(*) FILTER (WHERE LOWER(state) = 'closed') as closed_count
                    FROM incident.incidents;
                    """
                )
                row = cursor.fetchone()
                return {
                    "total": row[0] or 0,
                    "open": row[1] or 0,
                    "in_progress": row[2] or 0,
                    "pending": row[3] or 0,
                    "closed": row[4] or 0,
                }

    def get_incidents_by_state(self, state: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return incident summaries ordered newest-first, optionally filtered by state."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                if state and state.lower() != "all":
                    cursor.execute(
                        """
                        SELECT incident_id, short_description, category, subcategory,
                               assignment_group, assigned_to, criticality, state, opened_at
                        FROM incident.incidents
                        WHERE LOWER(state) = LOWER(%s)
                        ORDER BY opened_at DESC;
                        """,
                        (state,),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT incident_id, short_description, category, subcategory,
                               assignment_group, assigned_to, criticality, state, opened_at
                        FROM incident.incidents
                        ORDER BY opened_at DESC;
                        """
                    )
                return [_serialize_row(dict(r)) for r in cursor.fetchall()]

    def get_incident_by_id(self, incident_id: str) -> Optional[Dict[str, Any]]:
        """Fetch full ticket details (excluding vector column) for a single incident ID."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT incident_id, short_description, description, category, subcategory,
                           assignment_group, assigned_to, criticality, criticality_description,
                           state, opened_at, closed_at, opened_by, closed_by, resolution,
                           root_cause_analysis, service
                    FROM incident.incidents
                    WHERE LOWER(incident_id) = LOWER(%s);
                    """,
                    (incident_id,),
                )
                row = cursor.fetchone()
                return _serialize_row(dict(row)) if row else None


class AuditInterface:
    """Manages two-phase ticket updates (dry-run proposal, transactional commit, and rollback)."""

    def _normalize_updates(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Validate mutable fields, canonicalize state names, and map criticality descriptions."""
        clean: Dict[str, Any] = {}
        for key, val in updates.items():
            if key not in MUTABLE_FIELDS or val is None:
                continue
            if key == "state":
                matched = next((s for s in ALLOWED_STATES if s.lower() == str(val).strip().lower()), None)
                if not matched:
                    raise ValueError(f"Invalid state '{val}'. Allowed: {sorted(ALLOWED_STATES)}")
                clean["state"] = matched
            elif key == "criticality":
                crit = int(val)
                if crit < 1 or crit > 4:
                    raise ValueError("Criticality must be between 1 (Critical) and 4 (Very Low).")
                clean["criticality"] = crit
                clean["criticality_description"] = CRITICALITY_LABELS[crit]
            else:
                clean[key] = str(val).strip()
        if not clean:
            raise ValueError("No valid fields provided for update.")
        return clean

    def build_proposal(
        self,
        incident_id: str,
        updates: Dict[str, Any],
        actor: str,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Compute a non-destructive Before/After diff for review prior to committing."""
        clean_updates = self._normalize_updates(updates)
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {SNAPSHOT_COLUMNS} FROM incident.incidents WHERE LOWER(incident_id) = LOWER(%s);",
                    (incident_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Incident '{incident_id}' not found.")
                current = _serialize_row(dict(row))

        before_fields: Dict[str, Any] = {}
        after_fields: Dict[str, Any] = {}
        for k, new_val in clean_updates.items():
            if current.get(k) != new_val:
                before_fields[k] = current.get(k)
                after_fields[k] = new_val

        if not after_fields:
            raise ValueError(f"Incident {current['incident_id']} already has those exact values.")

        return {
            "incident_id": current["incident_id"],
            "short_description": current["short_description"],
            "actor": actor,
            "reason": reason or "Voice/Copilot requested update",
            "before": before_fields,
            "after": after_fields,
            "updates": clean_updates,
        }

    def commit_proposal(self, proposal: Dict[str, Any], actor: Optional[str] = None) -> Dict[str, Any]:
        """Atomically apply an approved proposal and log before/after JSONB to incident.incident_audit."""
        incident_id = proposal["incident_id"]
        updates = dict(proposal["updates"])
        effective_actor = actor or proposal.get("actor") or "Voice Copilot"
        reason = proposal.get("reason") or "Approved update"

        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {SNAPSHOT_COLUMNS} FROM incident.incidents WHERE incident_id = %s FOR UPDATE;",
                    (incident_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Incident '{incident_id}' not found.")
                before_snapshot = _serialize_row(dict(row))

                set_clauses = [f"{col} = %s" for col in updates]
                params: List[Any] = list(updates.values())

                if updates.get("state") == "Closed":
                    set_clauses.append("closed_at = COALESCE(closed_at, NOW())")
                    set_clauses.append("closed_by = %s")
                    params.append(effective_actor)
                elif "state" in updates and updates["state"] != "Closed":
                    set_clauses.append("closed_at = NULL")
                    set_clauses.append("closed_by = NULL")

                params.append(incident_id)
                cur.execute(
                    f"""
                    UPDATE incident.incidents
                    SET {', '.join(set_clauses)}
                    WHERE incident_id = %s
                    RETURNING {SNAPSHOT_COLUMNS};
                    """,
                    tuple(params),
                )
                after_snapshot = _serialize_row(dict(cur.fetchone()))

                cur.execute(
                    """
                    INSERT INTO incident.incident_audit
                        (incident_id, action, actor, reason, before_data, after_data)
                    VALUES
                        (%s, 'UPDATE', %s, %s, %s::jsonb, %s::jsonb)
                    RETURNING audit_id, incident_id, action, actor, reason,
                              before_data, after_data, rolled_back, rollback_of_id, created_at;
                    """,
                    (
                        incident_id,
                        effective_actor,
                        reason,
                        json.dumps(before_snapshot),
                        json.dumps(after_snapshot),
                    ),
                )
                audit_row = _serialize_row(dict(cur.fetchone()))
            conn.commit()

        logger.info(f"Committed audit_id={audit_row['audit_id']} for {incident_id} by {effective_actor}")
        return audit_row

    def rollback_audit(
        self,
        audit_id: int,
        actor: str = "Voice Copilot",
        reason: str = "Rollback requested",
    ) -> Dict[str, Any]:
        """Restore an incident to its pre-change snapshot and append a ROLLBACK audit record."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT audit_id, incident_id, action, before_data, rolled_back
                    FROM incident.incident_audit
                    WHERE audit_id = %s
                    FOR UPDATE;
                    """,
                    (audit_id,),
                )
                orig = cur.fetchone()
                if not orig:
                    raise ValueError(f"Audit entry #{audit_id} not found.")
                if orig["action"] != "UPDATE":
                    raise ValueError(f"Audit entry #{audit_id} is a {orig['action']}, not an UPDATE.")
                if orig["rolled_back"]:
                    raise ValueError(f"Audit entry #{audit_id} has already been rolled back.")

                incident_id = orig["incident_id"]
                before_data = orig["before_data"]

                cur.execute(
                    f"SELECT {SNAPSHOT_COLUMNS} FROM incident.incidents WHERE incident_id = %s FOR UPDATE;",
                    (incident_id,),
                )
                current_snapshot = _serialize_row(dict(cur.fetchone()))

                restore_cols = [
                    "state",
                    "criticality",
                    "criticality_description",
                    "assignment_group",
                    "assigned_to",
                    "resolution",
                    "root_cause_analysis",
                    "short_description",
                    "closed_at",
                    "closed_by",
                ]
                set_clauses = [f"{c} = %s" for c in restore_cols]
                params = [before_data.get(c) for c in restore_cols] + [incident_id]

                cur.execute(
                    f"""
                    UPDATE incident.incidents
                    SET {', '.join(set_clauses)}
                    WHERE incident_id = %s
                    RETURNING {SNAPSHOT_COLUMNS};
                    """,
                    tuple(params),
                )
                restored_snapshot = _serialize_row(dict(cur.fetchone()))

                cur.execute(
                    "UPDATE incident.incident_audit SET rolled_back = TRUE WHERE audit_id = %s;",
                    (audit_id,),
                )
                cur.execute(
                    """
                    INSERT INTO incident.incident_audit
                        (incident_id, action, actor, reason, before_data, after_data, rollback_of_id)
                    VALUES
                        (%s, 'ROLLBACK', %s, %s, %s::jsonb, %s::jsonb, %s)
                    RETURNING audit_id, incident_id, action, actor, reason,
                              before_data, after_data, rolled_back, rollback_of_id, created_at;
                    """,
                    (
                        incident_id,
                        actor,
                        reason,
                        json.dumps(current_snapshot),
                        json.dumps(restored_snapshot),
                        audit_id,
                    ),
                )
                rollback_row = _serialize_row(dict(cur.fetchone()))
            conn.commit()

        logger.info(f"Rolled back audit_id={audit_id} -> new rollback audit_id={rollback_row['audit_id']}")
        return rollback_row

    def list_audit_logs(self, limit: int = 25) -> List[Dict[str, Any]]:
        """List recent audit and rollback entries newest-first."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT audit_id, incident_id, action, actor, reason,
                           before_data, after_data, rolled_back, rollback_of_id, created_at
                    FROM incident.incident_audit
                    ORDER BY created_at DESC, audit_id DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
                return [_serialize_row(dict(r)) for r in cur.fetchall()]

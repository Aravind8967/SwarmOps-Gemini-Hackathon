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
    "description",
    "category",
    "subcategory",
    "service",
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

    CREATE TABLE IF NOT EXISTS conversation.conversations (
        conversation_id BIGSERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES identity.users(user_id) ON DELETE CASCADE,
        title VARCHAR(120) NOT NULL DEFAULT 'New Incident Session',
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_conversations_user_updated
        ON conversation.conversations(user_id, updated_at DESC);

    ALTER TABLE conversation.messages ADD COLUMN IF NOT EXISTS conversation_id BIGINT;
    ALTER TABLE conversation.messages ADD COLUMN IF NOT EXISTS source VARCHAR(20) NOT NULL DEFAULT 'text';
    ALTER TABLE conversation.messages ADD COLUMN IF NOT EXISTS route VARCHAR(30);
    CREATE INDEX IF NOT EXISTS idx_messages_conv_created
        ON conversation.messages(conversation_id, created_at, message_id);

    ALTER TABLE incident.incidents ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;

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
        CONSTRAINT chk_audit_action CHECK (action IN ('CREATE', 'UPDATE', 'DELETE', 'ROLLBACK'))
    );
    ALTER TABLE incident.incident_audit DROP CONSTRAINT IF EXISTS chk_audit_action;
    ALTER TABLE incident.incident_audit ADD CONSTRAINT chk_audit_action CHECK (action IN ('CREATE', 'UPDATE', 'DELETE', 'ROLLBACK'));
    CREATE INDEX IF NOT EXISTS idx_audit_incident_id ON incident.incident_audit(incident_id);
    CREATE INDEX IF NOT EXISTS idx_audit_created_at ON incident.incident_audit(created_at DESC);

    CREATE TABLE IF NOT EXISTS incident.incident_worknotes (
        note_id BIGSERIAL PRIMARY KEY,
        incident_id VARCHAR(30) NOT NULL REFERENCES incident.incidents(incident_id) ON DELETE CASCADE,
        note_type VARCHAR(30) NOT NULL DEFAULT 'WORKNOTE',
        state_at_entry VARCHAR(50),
        reason TEXT,
        worknote TEXT NOT NULL,
        author VARCHAR(100) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT chk_worknote_type CHECK (note_type IN ('WORKNOTE', 'STATE_CHANGE', 'WORKAROUND', 'RESOLUTION'))
    );
    CREATE INDEX IF NOT EXISTS idx_worknotes_incident_created
        ON incident.incident_worknotes(incident_id, created_at DESC, note_id DESC);
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(ddl)
            # Ensure a dedicated Demo Reviewer account exists for one-click hackathon demo login
            cur.execute(
                "SELECT user_id FROM identity.users WHERE LOWER(user_name) = 'demo reviewer';"
            )
            if not cur.fetchone():
                cur.execute(
                    "INSERT INTO identity.users (user_name, user_role, password) VALUES (%s, %s, %s);",
                    ("Demo Reviewer", "SRE Reviewer", "demo123"),
                )
            # Backfill legacy messages without conversation_id into a default session per user
            cur.execute(
                "SELECT DISTINCT user_id FROM conversation.messages WHERE conversation_id IS NULL;"
            )
            for (uid,) in cur.fetchall():
                cur.execute(
                    """
                    SELECT conversation_id FROM conversation.conversations
                    WHERE user_id = %s ORDER BY created_at ASC LIMIT 1;
                    """,
                    (uid,),
                )
                row = cur.fetchone()
                if row:
                    conv_id = row[0]
                else:
                    cur.execute(
                        """
                        INSERT INTO conversation.conversations (user_id, title)
                        VALUES (%s, 'Default Incident Session')
                        RETURNING conversation_id;
                        """,
                        (uid,),
                    )
                    conv_id = cur.fetchone()[0]
                cur.execute(
                    "UPDATE conversation.messages SET conversation_id = %s WHERE user_id = %s AND conversation_id IS NULL;",
                    (conv_id, uid),
                )
        conn.commit()
    logger.info("Verified PostgreSQL + pgvector schema (conversations, kb_chunks, incident_audit ready)")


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

    def _query_by_vector(
        self,
        query_embedding: List[float],
        top_k: int,
        similarity_threshold: float,
        source_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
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
                        "id": r["source_id"],
                        "source_type": r["source_type"],
                        "source_id": r["source_id"],
                        "title": r["title"],
                        "snippet": (r["chunk_text"] or "")[:220],
                        "chunk_text": r["chunk_text"],
                        "metadata": r["metadata"] or {},
                        "similarity": round(sim, 4),
                        "similarity_score": round(sim * 100, 1),
                    }
                )
        return results

    def search_kb_chunks(
        self,
        query: str,
        top_k: int = 6,
        similarity_threshold: float = 0.20,
        source_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Embed the query via gemini-embedding-001 (768d) and rank matching chunks in incident.kb_chunks."""
        query_embedding = generate_embedding(query, task_type="RETRIEVAL_QUERY")
        return self._query_by_vector(query_embedding, top_k, similarity_threshold, source_type=source_type)

    def search_kb_chunks_balanced(
        self,
        query: str,
        limit: int = 3,
        similarity_threshold: float = 0.20,
        exclude_id: Optional[str] = None,
    ) -> tuple:
        """
        Return (top_citations, all_matches) ensuring both SOP manuals and historical INCIDENTs
        are surfaced even when one source dominates exact matches.
        """
        query_embedding = generate_embedding(query, task_type="RETRIEVAL_QUERY")
        sop_hits = self._query_by_vector(query_embedding, top_k=4, similarity_threshold=similarity_threshold, source_type="SOP")
        inc_hits = self._query_by_vector(query_embedding, top_k=6, similarity_threshold=similarity_threshold, source_type="INCIDENT")

        if exclude_id:
            inc_hits = [h for h in inc_hits if h["source_id"].lower() != exclude_id.lower()]

        # Pick balanced multi-source top `limit` (e.g. top SOP + top INCIDENTs, sorted by similarity)
        chosen: List[Dict[str, Any]] = []
        seen = set()
        if sop_hits and inc_hits and limit >= 2:
            chosen.append(sop_hits[0])
            seen.add(("SOP", sop_hits[0]["source_id"]))
            chosen.append(inc_hits[0])
            seen.add(("INCIDENT", inc_hits[0]["source_id"]))

        combined = sorted(sop_hits + inc_hits, key=lambda x: x["similarity"], reverse=True)
        for item in combined:
            key = (item["source_type"], item["source_id"])
            if key not in seen and len(chosen) < limit:
                chosen.append(item)
                seen.add(key)

        chosen.sort(key=lambda x: x["similarity"], reverse=True)
        citations = [
            {
                "id": c["source_id"],
                "source_id": c["source_id"],
                "source_type": c["source_type"],
                "title": c["title"],
                "snippet": c["snippet"],
                "similarity": c["similarity"],
                "similarity_score": c["similarity_score"],
                "metadata": c.get("metadata", {}),
            }
            for c in chosen[:limit]
        ]
        return citations, combined[:6]

    @staticmethod
    def citations_from_sql_rows(rows: List[Dict[str, Any]], limit: int = 3) -> List[Dict[str, Any]]:
        """Build citation cards from SQL rows when incident records are returned."""
        items: List[Dict[str, Any]] = []
        for r in rows:
            inc_id = r.get("incident_id")
            if not inc_id:
                continue
            items.append(
                {
                    "id": inc_id,
                    "source_id": inc_id,
                    "source_type": "INCIDENT",
                    "title": r.get("short_description") or inc_id,
                    "snippet": (r.get("resolution") or r.get("description") or f"State: {r.get('state', 'N/A')}")[:220],
                    "similarity": 1.0,
                    "similarity_score": 100.0,
                    "metadata": {"state": r.get("state"), "category": r.get("category")},
                }
            )
            if len(items) >= limit:
                break
        return items


class ConversationInterface:
    """Manages multi-session conversations and unified text+voice message history in PostgreSQL."""

    def _ensure_user(self, cursor, user_id: int) -> None:
        cursor.execute("SELECT user_id FROM identity.users WHERE user_id = %s;", (user_id,))
        if not cursor.fetchone():
            cursor.execute(
                "INSERT INTO identity.users (user_id, user_name, user_role) VALUES (%s, %s, %s);",
                (user_id, f"User_{user_id}", "User"),
            )

    def list_conversations(self, user_id: int) -> List[Dict[str, Any]]:
        """List all conversations for a user ordered by most recently updated."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT
                        c.conversation_id,
                        c.user_id,
                        c.title,
                        c.created_at,
                        c.updated_at,
                        COUNT(m.message_id) AS message_count
                    FROM conversation.conversations c
                    LEFT JOIN conversation.messages m ON m.conversation_id = c.conversation_id
                    WHERE c.user_id = %s
                    GROUP BY c.conversation_id
                    ORDER BY c.updated_at DESC, c.conversation_id DESC;
                    """,
                    (user_id,),
                )
                return [_serialize_row(dict(r)) for r in cur.fetchall()]

    def create_conversation(self, user_id: int, title: str = "New Incident Session") -> Dict[str, Any]:
        """Create a new named conversation session for a user."""
        clean_title = (title or "New Incident Session").strip()[:120]
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                self._ensure_user(cur, user_id)
                cur.execute(
                    """
                    INSERT INTO conversation.conversations (user_id, title)
                    VALUES (%s, %s)
                    RETURNING conversation_id, user_id, title, created_at, updated_at;
                    """,
                    (user_id, clean_title),
                )
                row = _serialize_row(dict(cur.fetchone()))
            conn.commit()
        row["message_count"] = 0
        return row

    def get_or_create_default_conversation(self, user_id: int) -> Dict[str, Any]:
        """Return the user's latest conversation or create an initial session if none exists."""
        existing = self.list_conversations(user_id)
        if existing:
            return existing[0]
        return self.create_conversation(user_id, "Incident Ops Session #1")

    def rename_conversation(self, conversation_id: int, title: str) -> Optional[Dict[str, Any]]:
        """Update the title of an existing conversation."""
        clean_title = (title or "").strip()[:120]
        if not clean_title:
            raise ValueError("Conversation title cannot be empty.")
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE conversation.conversations
                    SET title = %s, updated_at = NOW()
                    WHERE conversation_id = %s
                    RETURNING conversation_id, user_id, title, created_at, updated_at;
                    """,
                    (clean_title, conversation_id),
                )
                row = cur.fetchone()
            conn.commit()
        return _serialize_row(dict(row)) if row else None

    def delete_conversation(self, conversation_id: int) -> bool:
        """Delete a conversation and its messages."""
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM conversation.conversations WHERE conversation_id = %s;",
                    (conversation_id,),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def save_message(
        self,
        user_id: int,
        role: str,
        content: str,
        conversation_id: Optional[int] = None,
        source: str = "text",
        route: Optional[str] = None,
    ) -> int:
        """Persist a text or voice message into the specified (or default) conversation."""
        if not content or not content.strip():
            return 0
        with get_connection() as conn:
            with conn.cursor() as cursor:
                self._ensure_user(cursor, user_id)
                target_conv_id = conversation_id
                if target_conv_id is None:
                    cursor.execute(
                        """
                        SELECT conversation_id FROM conversation.conversations
                        WHERE user_id = %s ORDER BY updated_at DESC, conversation_id DESC LIMIT 1;
                        """,
                        (user_id,),
                    )
                    row = cursor.fetchone()
                    if row:
                        target_conv_id = row[0]
                    else:
                        cursor.execute(
                            """
                            INSERT INTO conversation.conversations (user_id, title)
                            VALUES (%s, 'Incident Ops Session #1')
                            RETURNING conversation_id;
                            """,
                            (user_id,),
                        )
                        target_conv_id = cursor.fetchone()[0]

                cursor.execute(
                    """
                    INSERT INTO conversation.messages (user_id, conversation_id, role, source, route, content)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING message_id;
                    """,
                    (user_id, target_conv_id, role, source, route, content.strip()),
                )
                msg_id = cursor.fetchone()[0]
                cursor.execute(
                    "UPDATE conversation.conversations SET updated_at = NOW() WHERE conversation_id = %s;",
                    (target_conv_id,),
                )
            conn.commit()
            return msg_id

    def get_last_messages(
        self,
        user_id: int,
        limit: int = 50,
        conversation_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch recent messages in chronological order, scoped by conversation_id if provided."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                if conversation_id is not None:
                    cursor.execute(
                        """
                        SELECT message_id, conversation_id, role, source, route, content, created_at
                        FROM conversation.messages
                        WHERE conversation_id = %s
                        ORDER BY created_at DESC, message_id DESC
                        LIMIT %s
                        """,
                        (conversation_id, limit),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT message_id, conversation_id, role, source, route, content, created_at
                        FROM conversation.messages
                        WHERE user_id = %s
                        ORDER BY created_at DESC, message_id DESC
                        LIMIT %s
                        """,
                        (user_id, limit),
                    )
                rows = [_serialize_row(dict(r)) for r in cursor.fetchall()]
                rows.reverse()
                return rows

    def clear_history(self, user_id: int, conversation_id: Optional[int] = None) -> bool:
        """Delete messages for a specific conversation (or all messages for the user)."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                if conversation_id is not None:
                    cursor.execute(
                        "DELETE FROM conversation.messages WHERE conversation_id = %s;",
                        (conversation_id,),
                    )
                else:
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

    def get_or_create_demo_user(self) -> Dict[str, Any]:
        """Return the seeded Demo Reviewer account for one-click hackathon reviewer login."""
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT user_id, user_name, user_role, created_at
                    FROM identity.users
                    WHERE LOWER(user_name) = 'demo reviewer'
                    LIMIT 1;
                    """
                )
                user = cursor.fetchone()
                if not user:
                    cursor.execute(
                        """
                        INSERT INTO identity.users (user_name, user_role, password)
                        VALUES ('Demo Reviewer', 'SRE Reviewer', 'demo123')
                        RETURNING user_id, user_name, user_role, created_at;
                        """
                    )
                    user = cursor.fetchone()
                    conn.commit()
                return {
                    "user_id": user[0],
                    "user_name": user[1],
                    "user_role": user[2],
                    "created_at": str(user[3]),
                    "is_demo": True,
                }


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

    def search_incidents(self, query: str, limit: int = 15) -> List[Dict[str, Any]]:
        """Search incidents by exact/partial incident_id or short description."""
        q = (query or "").strip()
        if not q:
            return []
        like_q = f"%{q}%"
        prefix_q = f"{q}%"
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT incident_id, short_description, category, subcategory,
                           assignment_group, assigned_to, criticality, state, opened_at, updated_at
                    FROM incident.incidents
                    WHERE incident_id ILIKE %s OR short_description ILIKE %s
                    ORDER BY
                        CASE WHEN LOWER(incident_id) = LOWER(%s) THEN 0
                             WHEN incident_id ILIKE %s THEN 1
                             ELSE 2 END,
                        opened_at DESC
                    LIMIT %s;
                    """,
                    (like_q, like_q, q, prefix_q, limit),
                )
                return [_serialize_row(dict(r)) for r in cur.fetchall()]

    def get_incident_by_id(self, incident_id: str) -> Optional[Dict[str, Any]]:
        """Fetch full ticket details (excluding vector column) for a single incident ID."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT incident_id, short_description, description, category, subcategory,
                           assignment_group, assigned_to, criticality, criticality_description,
                           state, opened_at, closed_at, created_at, updated_at,
                           opened_by, closed_by, resolution, root_cause_analysis, service
                    FROM incident.incidents
                    WHERE LOWER(incident_id) = LOWER(%s);
                    """,
                    (incident_id,),
                )
                row = cursor.fetchone()
                return _serialize_row(dict(row)) if row else None

    def _build_doc_text(self, inc: Dict[str, Any]) -> str:
        return (
            f"Incident ID: {inc['incident_id']}\n"
            f"Problem: {inc.get('short_description', '')}\n"
            f"Description: {inc.get('description') or ''}\n"
            f"Category: {inc.get('category') or ''} > {inc.get('subcategory') or ''}\n"
            f"Service: {inc.get('service') or ''}\n"
            f"Assignment Group: {inc.get('assignment_group') or ''}\n"
            f"State: {inc.get('state', 'Open')}\n"
            f"Root Cause: {inc.get('root_cause_analysis') or 'Not available'}\n"
            f"Resolution: {inc.get('resolution') or 'Not available'}"
        )

    def _sync_kb_embedding(self, cur, incident_row: Dict[str, Any]) -> None:
        """Recompute 768-dim Gemini embedding and upsert into incident.incidents and incident.kb_chunks."""
        doc_text = self._build_doc_text(incident_row)
        vec = generate_embedding(doc_text, task_type="RETRIEVAL_DOCUMENT")
        cur.execute(
            "UPDATE incident.incidents SET document_text = %s, embedding = %s WHERE incident_id = %s;",
            (doc_text, vec, incident_row["incident_id"]),
        )
        cur.execute(
            """
            INSERT INTO incident.kb_chunks (source_type, source_id, title, chunk_text, metadata, embedding)
            VALUES ('INCIDENT', %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (source_type, source_id) DO UPDATE SET
                title = EXCLUDED.title,
                chunk_text = EXCLUDED.chunk_text,
                metadata = EXCLUDED.metadata,
                embedding = EXCLUDED.embedding;
            """,
            (
                incident_row["incident_id"],
                incident_row["short_description"],
                doc_text,
                json.dumps(
                    {
                        "category": incident_row.get("category"),
                        "subcategory": incident_row.get("subcategory"),
                        "service": incident_row.get("service"),
                        "state": incident_row.get("state"),
                        "criticality": incident_row.get("criticality"),
                        "assignment_group": incident_row.get("assignment_group"),
                    }
                ),
                vec,
            ),
        )

    def create_incident(self, payload: Dict[str, Any], actor: str = "SRE Engineer") -> Dict[str, Any]:
        """Manually create a new incident ticket, embed it in 768d pgvector, and log optional initial worknote."""
        state = next(
            (s for s in ALLOWED_STATES if s.lower() == str(payload.get("state", "Open")).strip().lower()),
            "Open",
        )
        crit = int(payload.get("criticality") or 3)
        if crit < 1 or crit > 4:
            raise ValueError("Criticality must be between 1 and 4.")
        crit_desc = CRITICALITY_LABELS[crit]

        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                inc_id = (payload.get("incident_id") or "").strip().upper()
                if not inc_id:
                    cur.execute("SELECT COALESCE(MAX(id), 0) + 1 AS next_num FROM incident.incidents;")
                    next_num = int(cur.fetchone()["next_num"])
                    inc_id = f"INC2026{next_num:04d}"
                    while True:
                        cur.execute("SELECT 1 FROM incident.incidents WHERE incident_id = %s;", (inc_id,))
                        if not cur.fetchone():
                            break
                        next_num += 1
                        inc_id = f"INC2026{next_num:04d}"

                cur.execute(
                    """
                    INSERT INTO incident.incidents (
                        incident_id, short_description, description, category, subcategory,
                        assignment_group, assigned_to, criticality, criticality_description,
                        state, opened_at, opened_by, resolution, root_cause_analysis, service,
                        closed_at, closed_by
                    )
                    VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, NOW(), %s, %s, %s, %s,
                        CASE WHEN %s = 'Closed' THEN NOW() ELSE NULL END,
                        CASE WHEN %s = 'Closed' THEN %s ELSE NULL END
                    )
                    RETURNING incident_id, short_description, description, category, subcategory,
                              assignment_group, assigned_to, criticality, criticality_description,
                              state, opened_at, closed_at, opened_by, closed_by, resolution,
                              root_cause_analysis, service;
                    """,
                    (
                        inc_id,
                        payload["short_description"].strip(),
                        (payload.get("description") or "").strip() or None,
                        (payload.get("category") or "Software").strip(),
                        (payload.get("subcategory") or "Application").strip(),
                        (payload.get("assignment_group") or "SRE Operations").strip(),
                        (payload.get("assigned_to") or actor).strip(),
                        crit,
                        crit_desc,
                        state,
                        actor,
                        (payload.get("resolution") or "").strip() or None,
                        (payload.get("root_cause_analysis") or "").strip() or None,
                        (payload.get("service") or "Platform").strip(),
                        state,
                        state,
                        actor,
                    ),
                )
                created = _serialize_row(dict(cur.fetchone()))

                initial_note = (payload.get("worknote") or "").strip()
                if initial_note:
                    cur.execute(
                        """
                        INSERT INTO incident.incident_worknotes
                            (incident_id, note_type, state_at_entry, reason, worknote, author)
                        VALUES (%s, 'WORKNOTE', %s, %s, %s, %s);
                        """,
                        (inc_id, state, "Initial ticket creation", initial_note, actor),
                    )

                try:
                    self._sync_kb_embedding(cur, created)
                except Exception as emb_err:
                    logger.warning(f"Embedding sync skipped for {inc_id}: {emb_err}")
            conn.commit()
        return created

    def delete_incident(self, incident_id: str) -> bool:
        """Delete an incident ticket and remove its corresponding KB vector chunk."""
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM incident.kb_chunks WHERE source_type = 'INCIDENT' AND LOWER(source_id) = LOWER(%s);",
                    (incident_id,),
                )
                cur.execute(
                    "DELETE FROM incident.incidents WHERE LOWER(incident_id) = LOWER(%s);",
                    (incident_id,),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def add_worknote(
        self,
        incident_id: str,
        worknote: str,
        author: str = "SRE Engineer",
        note_type: str = "WORKNOTE",
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Append a worknote/workaround entry common across all incident states."""
        clean_note = (worknote or "").strip()
        if not clean_note:
            raise ValueError("Worknote text cannot be empty.")
        valid_type = note_type.upper() if note_type.upper() in {"WORKNOTE", "STATE_CHANGE", "WORKAROUND", "RESOLUTION"} else "WORKNOTE"

        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT incident_id, state FROM incident.incidents WHERE LOWER(incident_id) = LOWER(%s);",
                    (incident_id,),
                )
                inc = cur.fetchone()
                if not inc:
                    raise ValueError(f"Incident '{incident_id}' not found.")

                cur.execute(
                    """
                    INSERT INTO incident.incident_worknotes
                        (incident_id, note_type, state_at_entry, reason, worknote, author)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING note_id, incident_id, note_type, state_at_entry, reason, worknote, author, created_at;
                    """,
                    (inc["incident_id"], valid_type, inc["state"], reason, clean_note, author),
                )
                entry = _serialize_row(dict(cur.fetchone()))
            conn.commit()
        return entry

    def get_worknotes(self, incident_id: str) -> List[Dict[str, Any]]:
        """Retrieve all worknotes and state-change notes for an incident newest-first."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT note_id, incident_id, note_type, state_at_entry, reason, worknote, author, created_at
                    FROM incident.incident_worknotes
                    WHERE LOWER(incident_id) = LOWER(%s)
                    ORDER BY created_at DESC, note_id DESC;
                    """,
                    (incident_id,),
                )
                return [_serialize_row(dict(r)) for r in cur.fetchall()]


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
        worknote: str = "",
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

        clean_note = (worknote or "").strip()
        if clean_note:
            before_fields["worknote"] = "—"
            after_fields["worknote"] = clean_note

        if not after_fields:
            raise ValueError(f"Incident {current['incident_id']} already has those exact values.")

        return {
            "incident_id": current["incident_id"],
            "short_description": current["short_description"],
            "current_state": current["state"],
            "actor": actor,
            "reason": (reason or "").strip() or "Voice/Copilot requested update",
            "worknote": clean_note,
            "before": before_fields,
            "after": after_fields,
            "updates": clean_updates,
        }

    def commit_proposal(self, proposal: Dict[str, Any], actor: Optional[str] = None) -> Dict[str, Any]:
        """Atomically apply an approved CREATE or UPDATE proposal, log audit JSONB, and record worknotes."""
        effective_actor = actor or proposal.get("actor") or "Voice Copilot"
        reason = proposal.get("reason") or "Approved update"

        if proposal.get("proposal_type") == "DELETE":
            incident_id = proposal["incident_id"]
            inc_iface = IncidentInterface()
            before_full = inc_iface.get_incident_by_id(incident_id)
            if not before_full:
                raise ValueError(f"Incident '{incident_id}' not found.")
            inc_iface.delete_incident(incident_id)
            with get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        INSERT INTO incident.incident_audit
                            (incident_id, action, actor, reason, before_data, after_data)
                        VALUES
                            (%s, 'DELETE', %s, %s, %s::jsonb, '{"deleted": true}'::jsonb)
                        RETURNING audit_id, incident_id, action, actor, reason,
                                  before_data, after_data, rolled_back, rollback_of_id, created_at;
                        """,
                        (
                            incident_id,
                            effective_actor,
                            reason,
                            json.dumps(before_full),
                        ),
                    )
                    audit_row = _serialize_row(dict(cur.fetchone()))
                conn.commit()
            logger.info(f"Committed DELETE audit_id={audit_row['audit_id']} for {incident_id}")
            return audit_row

        if proposal.get("proposal_type") == "CREATE":
            created = IncidentInterface().create_incident(proposal["payload"], actor=effective_actor)
            with get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        INSERT INTO incident.incident_audit
                            (incident_id, action, actor, reason, before_data, after_data)
                        VALUES
                            (%s, 'CREATE', %s, %s, '{}'::jsonb, %s::jsonb)
                        RETURNING audit_id, incident_id, action, actor, reason,
                                  before_data, after_data, rolled_back, rollback_of_id, created_at;
                        """,
                        (
                            created["incident_id"],
                            effective_actor,
                            reason,
                            json.dumps(created),
                        ),
                    )
                    audit_row = _serialize_row(dict(cur.fetchone()))
                conn.commit()
            logger.info(f"Committed CREATE audit_id={audit_row['audit_id']} for {created['incident_id']}")
            return audit_row

        incident_id = proposal["incident_id"]
        updates = dict(proposal["updates"])
        worknote = (proposal.get("worknote") or "").strip()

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
                set_clauses.append("updated_at = NOW()")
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

                # Persist a worknote/workaround/state-change entry whenever state changed or note/resolution provided
                state_changed = "state" in updates and updates["state"] != before_snapshot.get("state")
                note_body = worknote or updates.get("resolution") or (
                    f"State changed from {before_snapshot.get('state')} to {after_snapshot.get('state')}"
                    if state_changed
                    else ""
                )
                if note_body:
                    note_type = (
                        "RESOLUTION"
                        if after_snapshot.get("state") == "Closed"
                        else "STATE_CHANGE"
                        if state_changed
                        else "WORKAROUND"
                    )
                    cur.execute(
                        """
                        INSERT INTO incident.incident_worknotes
                            (incident_id, note_type, state_at_entry, reason, worknote, author)
                        VALUES (%s, %s, %s, %s, %s, %s);
                        """,
                        (
                            incident_id,
                            note_type,
                            after_snapshot.get("state"),
                            reason,
                            note_body,
                            effective_actor,
                        ),
                    )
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
                if orig["action"] not in ("UPDATE", "DELETE"):
                    raise ValueError(f"Audit entry #{audit_id} is a {orig['action']}, which cannot be rolled back.")
                if orig["rolled_back"]:
                    raise ValueError(f"Audit entry #{audit_id} has already been rolled back.")

                incident_id = orig["incident_id"]
                before_data = orig["before_data"]

                if orig["action"] == "DELETE":
                    restored_snapshot = IncidentInterface().create_incident(before_data, actor=actor)
                    cur.execute(
                        "UPDATE incident.incident_audit SET rolled_back = TRUE WHERE audit_id = %s;",
                        (audit_id,),
                    )
                    cur.execute(
                        """
                        INSERT INTO incident.incident_audit
                            (incident_id, action, actor, reason, before_data, after_data, rollback_of_id)
                        VALUES
                            (%s, 'ROLLBACK', %s, %s, '{"deleted": true}'::jsonb, %s::jsonb, %s)
                        RETURNING audit_id, incident_id, action, actor, reason,
                                  before_data, after_data, rolled_back, rollback_of_id, created_at;
                        """,
                        (
                            incident_id,
                            actor,
                            reason,
                            json.dumps(restored_snapshot),
                            audit_id,
                        ),
                    )
                    rollback_row = _serialize_row(dict(cur.fetchone()))
                    conn.commit()
                    logger.info(f"Rolled back DELETE audit_id={audit_id} -> restored {incident_id}")
                    return rollback_row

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

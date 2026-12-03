import json
import logging
import os
import re
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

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


def get_db_config() -> Dict[str, Any]:
    return {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "5432")),
        "database": os.getenv("DB_NAME", "incident_db"),
        "user": os.getenv("DB_USER", "postgres"),
        "password": os.getenv("DB_PASS", "postgres123"),
    }


@contextmanager
def get_connection():
    conn = psycopg2.connect(**get_db_config())
    try:
        yield conn
    finally:
        conn.close()


def ensure_schema() -> None:
    """Idempotently ensure Hackathon tables (kb_chunks, incident_audit) exist."""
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
    out: Dict[str, Any] = {}
    for k, v in row.items():
        if k == "embedding":
            continue
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


# ================================= SQL =====================================
class SQLInterface:
    FORBIDDEN_KEYWORDS = re.compile(
        r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|EXECUTE)\b",
        re.IGNORECASE,
    )

    def generate_sql(self, question: str) -> str:
        prompt = f"{SQL_SYSTEM_PROMPT}\n\nUser Question: {question}\nSQL Query:"
        raw_response = generate_text(prompt, temperature=0.0, max_output_tokens=350)
        match = re.search(r"```sql\s*(.*?)\s*```", raw_response, re.DOTALL | re.IGNORECASE)
        sql = match.group(1).strip() if match else raw_response.strip()
        sql = sql.strip("`").strip()
        return sql

    def _validate_readonly_sql(self, sql: str) -> str:
        cleaned = sql.strip().rstrip(";").strip()
        if not cleaned.lower().startswith("select"):
            raise ValueError("Only SELECT queries are permitted.")
        if ";" in cleaned:
            raise ValueError("Multiple SQL statements are not permitted.")
        if self.FORBIDDEN_KEYWORDS.search(cleaned):
            raise ValueError("Mutating or DDL SQL keywords are forbidden.")
        return cleaned

    def sql_assistent(self, question: str, limit: int = 15) -> List[Dict[str, Any]]:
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


# ======================== Vector search =======================================
class VectorInterface:
    def generate_embedding(self, text: str, task_type: str = "RETRIEVAL_QUERY") -> List[float]:
        return generate_embedding(text, task_type=task_type)

    def vector_search(
        self,
        query: str,
        top_k: int = 5,
        similarity_threshold: float = 0.45,
    ) -> List[Dict[str, Any]]:
        query_embedding = self.generate_embedding(query, task_type="RETRIEVAL_QUERY")

        try:
            with get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT
                            incident_id,
                            short_description,
                            description,
                            category,
                            subcategory,
                            assignment_group,
                            criticality,
                            criticality_description,
                            state,
                            resolution,
                            root_cause_analysis,
                            service,
                            1 - (embedding <=> %s::vector) AS similarity
                        FROM incident.incidents
                        WHERE embedding IS NOT NULL
                        ORDER BY embedding <=> %s::vector
                        LIMIT %s;
                        """,
                        (query_embedding, query_embedding, top_k),
                    )
                    rows = cur.fetchall()
        except psycopg2.Error as e:
            logger.error(f"Database query failed during vector search: {e}")
            return []

        results = []
        for r in rows:
            sim = max(0.0, min(1.0, float(r["similarity"])))
            if sim >= similarity_threshold:
                item = dict(r)
                item["similarity"] = round(sim, 4)
                results.append(item)
        return results

    def search_kb_chunks(
        self,
        query: str,
        top_k: int = 5,
        similarity_threshold: float = 0.40,
        source_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Search unified incident.kb_chunks (SOPs + past incidents) using 768d Gemini embeddings."""
        query_embedding = self.generate_embedding(query, task_type="RETRIEVAL_QUERY")

        try:
            with get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    if source_type in ("SOP", "INCIDENT"):
                        cur.execute(
                            """
                            SELECT
                                chunk_id,
                                source_type,
                                source_id,
                                title,
                                chunk_text,
                                metadata,
                                1 - (embedding <=> %s::vector) AS similarity
                            FROM incident.kb_chunks
                            WHERE embedding IS NOT NULL AND source_type = %s
                            ORDER BY embedding <=> %s::vector
                            LIMIT %s;
                            """,
                            (query_embedding, source_type, query_embedding, top_k),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT
                                chunk_id,
                                source_type,
                                source_id,
                                title,
                                chunk_text,
                                metadata,
                                1 - (embedding <=> %s::vector) AS similarity
                            FROM incident.kb_chunks
                            WHERE embedding IS NOT NULL
                            ORDER BY embedding <=> %s::vector
                            LIMIT %s;
                            """,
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


# ========================== Conversation ===================================
class ConversationInterface:
    def save_message(self, user_id: int, role: str, content: str) -> None:
        with get_connection() as conn:
            cursor = conn.cursor()
            try:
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
            except Exception as e:
                conn.rollback()
                logger.error(f"Error saving conversation message: {e}")
            finally:
                cursor.close()

    def get_last_messages(self, user_id: int, limit: int = 5) -> List[Dict[str, Any]]:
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
        with get_connection() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute("DELETE FROM conversation.messages WHERE user_id = %s;", (user_id,))
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise
            finally:
                cursor.close()


class UserInterface:
    def insert_user(self, user_name: str, user_role: str, password: str) -> Dict[str, Any]:
        with get_connection() as conn:
            cursor = conn.cursor()
            try:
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
            finally:
                cursor.close()

    def get_user(self, user_name: str) -> Optional[Dict[str, Any]]:
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM identity.users WHERE user_name LIKE %s;", (user_name,))
                user = cursor.fetchone()
                if not user:
                    return None
                return {
                    "user_id": user[0],
                    "user_name": user[1],
                    "user_role": user[2],
                    "created_at": str(user[3]),
                    "password": user[4],
                }

    def authenticate_user(self, user_name: str, password: str) -> Optional[Dict[str, Any]]:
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
    def get_stats(self) -> Dict[str, int]:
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


# ========================== Audit & Safe Mutations ===========================
class AuditInterface:
    def _normalize_updates(self, updates: Dict[str, Any]) -> Dict[str, Any]:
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
        clean_updates = self._normalize_updates(updates)
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT incident_id, short_description, state, criticality,
                           criticality_description, assignment_group, assigned_to,
                           resolution, root_cause_analysis, closed_at, closed_by
                    FROM incident.incidents
                    WHERE LOWER(incident_id) = LOWER(%s);
                    """,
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
        incident_id = proposal["incident_id"]
        updates = dict(proposal["updates"])
        effective_actor = actor or proposal.get("actor") or "Voice Copilot"
        reason = proposal.get("reason") or "Approved update"

        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT incident_id, state, criticality, criticality_description,
                           assignment_group, assigned_to, resolution, root_cause_analysis,
                           short_description, closed_at, closed_by
                    FROM incident.incidents
                    WHERE incident_id = %s
                    FOR UPDATE;
                    """,
                    (incident_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Incident '{incident_id}' not found.")
                before_snapshot = _serialize_row(dict(row))

                set_clauses = []
                params: List[Any] = []
                for col, val in updates.items():
                    set_clauses.append(f"{col} = %s")
                    params.append(val)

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
                    RETURNING incident_id, state, criticality, criticality_description,
                              assignment_group, assigned_to, resolution, root_cause_analysis,
                              short_description, closed_at, closed_by;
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
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT audit_id, incident_id, action, before_data, after_data, rolled_back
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
                    """
                    SELECT incident_id, state, criticality, criticality_description,
                           assignment_group, assigned_to, resolution, root_cause_analysis,
                           short_description, closed_at, closed_by
                    FROM incident.incidents
                    WHERE incident_id = %s
                    FOR UPDATE;
                    """,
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
                params = [before_data.get(c) for c in restore_cols]
                params.append(incident_id)

                cur.execute(
                    f"""
                    UPDATE incident.incidents
                    SET {', '.join(set_clauses)}
                    WHERE incident_id = %s
                    RETURNING incident_id, state, criticality, criticality_description,
                              assignment_group, assigned_to, resolution, root_cause_analysis,
                              short_description, closed_at, closed_by;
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

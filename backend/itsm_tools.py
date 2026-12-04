import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from google.genai import types

from database import AuditInterface, IncidentInterface, SQLInterface, VectorInterface

logger = logging.getLogger("incident_backend.itsm_tools")

sql_interface = SQLInterface()
vector_interface = VectorInterface()
incident_interface = IncidentInterface()
audit_interface = AuditInterface()

# Shared proposal cache so both Voice tool calls and React HUD Approve buttons work seamlessly
PROPOSAL_REGISTRY: Dict[str, Dict[str, Any]] = {}


def get_voice_tool_declarations() -> List[types.Tool]:
    """Return Gemini Live function declarations for read, RAG, dry-run diff, commit, and rollback."""
    declarations = [
        types.FunctionDeclaration(
            name="get_incident_stats",
            description="Get live counts of total, Open, In Progress, Pending, and Closed incidents.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="lookup_incident",
            description="Fetch full details of a specific incident ticket by its ID (e.g., INC20260465).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "incident_id": types.Schema(
                        type=types.Type.STRING,
                        description="Incident ID such as INC20260465",
                    )
                },
                required=["incident_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="query_incidents_sql",
            description=(
                "Run a read-only SQL analytics query over incident.incidents for counts, rankings, "
                "filtering by state, criticality (1=Critical..4=Low), category, service, or assignee."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "question": types.Schema(
                        type=types.Type.STRING,
                        description="Natural language question to convert into a SELECT query",
                    )
                },
                required=["question"],
            ),
        ),
        types.FunctionDeclaration(
            name="search_knowledge_base",
            description=(
                "Semantic vector search (768-dim pgvector) across SRE Standard Operating Procedures (SOPs) "
                "and historical resolved incidents. Always use this for troubleshooting, root cause, or past failures."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(
                        type=types.Type.STRING,
                        description="Error message, symptom, service, or troubleshooting query",
                    ),
                    "top_k": types.Schema(
                        type=types.Type.INTEGER,
                        description="Number of citations to return (default 4)",
                    ),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="propose_incident_update",
            description=(
                "Prepare a safe dry-run Before/After diff for updating an incident ticket WITHOUT applying it yet. "
                "MANDATORY RULES: (1) EVERY incident update or state change REQUIRES both 'reason' AND 'worknote'. "
                "(2) Closing ('Closed') ALSO REQUIRES 'resolution' (workaround or permanent fix). "
                "If the engineer missed giving 'reason' or 'worknote' (or 'resolution' when closing), ask them first."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "incident_id": types.Schema(type=types.Type.STRING, description="Target incident ID"),
                    "state": types.Schema(
                        type=types.Type.STRING,
                        description="Optional new state: Open, In Progress, Pending, or Closed",
                    ),
                    "criticality": types.Schema(
                        type=types.Type.INTEGER,
                        description="Optional criticality level: 1=Critical, 2=High, 3=Medium, 4=Very Low",
                    ),
                    "assignment_group": types.Schema(type=types.Type.STRING, description="Optional new assignment group"),
                    "assigned_to": types.Schema(type=types.Type.STRING, description="Optional new assignee name"),
                    "worknote": types.Schema(
                        type=types.Type.STRING,
                        description="MANDATORY for all updates: worknote or workaround explaining the change",
                    ),
                    "resolution": types.Schema(
                        type=types.Type.STRING,
                        description="Required when state='Closed': workaround or resolution applied",
                    ),
                    "root_cause_analysis": types.Schema(type=types.Type.STRING, description="Optional RCA summary"),
                    "reason": types.Schema(
                        type=types.Type.STRING,
                        description="MANDATORY for all updates: reason for updating or changing state",
                    ),
                },
                required=["incident_id", "reason", "worknote"],
            ),
        ),
        types.FunctionDeclaration(
            name="add_incident_worknote",
            description=(
                "Add a worknote or workaround note to an incident in ANY state without changing its state."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "incident_id": types.Schema(type=types.Type.STRING, description="Target incident ID"),
                    "worknote": types.Schema(type=types.Type.STRING, description="Worknote or workaround text"),
                    "note_type": types.Schema(
                        type=types.Type.STRING,
                        description="WORKNOTE or WORKAROUND",
                    ),
                    "reason": types.Schema(type=types.Type.STRING, description="Optional context or reason"),
                },
                required=["incident_id", "worknote"],
            ),
        ),
        types.FunctionDeclaration(
            name="propose_create_incident",
            description=(
                "Prepare a safe dry-run proposal to CREATE a new incident ticket. "
                "Collect at minimum a short_description (and optional description, category, service, criticality 1-4, assignment_group, assigned_to, worknote), "
                "then confirm with the engineer before calling commit_incident_update."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "short_description": types.Schema(type=types.Type.STRING, description="Short problem summary"),
                    "description": types.Schema(type=types.Type.STRING, description="Detailed problem description"),
                    "category": types.Schema(type=types.Type.STRING, description="Cloud, Container, DevOps, or Software"),
                    "subcategory": types.Schema(type=types.Type.STRING, description="Subcategory"),
                    "service": types.Schema(type=types.Type.STRING, description="Affected service name"),
                    "criticality": types.Schema(type=types.Type.INTEGER, description="1=Critical, 2=High, 3=Medium, 4=Very Low"),
                    "state": types.Schema(type=types.Type.STRING, description="Initial state (default Open)"),
                    "assignment_group": types.Schema(type=types.Type.STRING, description="Target team"),
                    "assigned_to": types.Schema(type=types.Type.STRING, description="Assignee name"),
                    "worknote": types.Schema(type=types.Type.STRING, description="Initial triage note or workaround"),
                    "reason": types.Schema(type=types.Type.STRING, description="Reason for opening the ticket"),
                },
                required=["short_description"],
            ),
        ),
        types.FunctionDeclaration(
            name="propose_delete_incident",
            description=(
                "Prepare a safe dry-run proposal to DELETE an incident ticket (e.g., created by mistake). "
                "Requires incident_id AND reason. Ask the engineer for confirmation before calling commit_incident_update."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "incident_id": types.Schema(type=types.Type.STRING, description="Incident ID to delete"),
                    "reason": types.Schema(type=types.Type.STRING, description="Reason for deleting the incident"),
                },
                required=["incident_id", "reason"],
            ),
        ),
        types.FunctionDeclaration(
            name="commit_incident_update",
            description=(
                "Commit a previously proposed incident CREATE, UPDATE, or DELETE proposal after the engineer explicitly confirms. "
                "Writes an immutable audit record to incident.incident_audit."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "proposal_id": types.Schema(
                        type=types.Type.STRING,
                        description="The proposal_id returned by propose_create_incident, propose_incident_update, or propose_delete_incident",
                    )
                },
                required=["proposal_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="rollback_incident_update",
            description="Roll back a previously committed incident audit entry by its audit_id.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "audit_id": types.Schema(
                        type=types.Type.INTEGER,
                        description="Audit ID to roll back",
                    ),
                    "reason": types.Schema(
                        type=types.Type.STRING,
                        description="Reason for rollback",
                    ),
                },
                required=["audit_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_recent_audits",
            description="List recent incident audit trail entries including audit_id and rollback availability.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "limit": types.Schema(type=types.Type.INTEGER, description="Max rows to fetch (default 5)"),
                },
            ),
        ),
    ]
    return [types.Tool(function_declarations=declarations)]


class ITSMToolExecutor:
    """Executes Gemini Live tool calls against PostgreSQL/pgvector and emits Telemetry HUD events."""

    def __init__(self, actor: str = "SRE Engineer"):
        """Initialize tool executor bound to the active engineer's display name."""
        self.actor = actor

    def execute(self, name: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """Execute a Gemini tool call synchronously and return (tool_response, hud_events)."""
        hud_events: List[Dict[str, Any]] = []
        args = args or {}

        try:
            if name == "get_incident_stats":
                stats = incident_interface.get_stats()
                return {"status": "ok", "stats": stats}, hud_events

            if name == "lookup_incident":
                inc_id = str(args.get("incident_id", "")).strip()
                inc = incident_interface.get_incident_by_id(inc_id)
                if not inc:
                    return {"status": "not_found", "error": f"Incident {inc_id} not found"}, hud_events
                worknotes = incident_interface.get_worknotes(inc["incident_id"])
                primary_citation = {
                    "id": inc["incident_id"],
                    "source_type": "INCIDENT",
                    "source_id": inc["incident_id"],
                    "title": inc["short_description"],
                    "snippet": (inc.get("resolution") or inc.get("description") or "")[:220],
                    "similarity": 1.0,
                    "similarity_score": 100.0,
                    "metadata": {"state": inc.get("state"), "category": inc.get("category")},
                }
                related_citations, _ = vector_interface.search_kb_chunks_balanced(
                    inc["short_description"],
                    limit=2,
                    similarity_threshold=0.20,
                    exclude_id=inc["incident_id"],
                )
                hud_events.append(
                    {
                        "type": "citations",
                        "query": inc_id,
                        "items": [primary_citation] + related_citations[:2],
                    }
                )
                # Return concise summary fields to prevent voice repetition loops on very long descriptions
                compact_inc = dict(inc)
                for text_col in ("description", "resolution", "root_cause_analysis"):
                    if compact_inc.get(text_col) and len(compact_inc[text_col]) > 280:
                        compact_inc[text_col] = compact_inc[text_col][:277] + "..."
                compact_inc["recent_worknotes"] = worknotes[:3]
                return {"status": "ok", "incident": compact_inc}, hud_events

            if name == "query_incidents_sql":
                question = str(args.get("question", "")).strip()
                rows = sql_interface.sql_assistent(question, limit=12)
                citations = vector_interface.citations_from_sql_rows(rows, limit=3)
                if not citations:
                    # Aggregate/COUNT SQL queries (e.g. "how many CI/CD failure incidents?") also surface top-3 similar KB matches
                    citations, _ = vector_interface.search_kb_chunks_balanced(
                        question, limit=3, similarity_threshold=0.20
                    )
                if citations:
                    hud_events.append({"type": "citations", "query": question, "items": citations})
                return {"status": "ok", "count": len(rows), "rows": rows}, hud_events

            if name == "search_knowledge_base":
                query = str(args.get("query", "")).strip()
                citations, all_matches = vector_interface.search_kb_chunks_balanced(
                    query,
                    limit=3,
                    similarity_threshold=0.20,
                )
                if citations:
                    hud_events.append({"type": "citations", "query": query, "items": citations})
                return {
                    "status": "ok",
                    "matches": [
                        {
                            "id": m["source_id"],
                            "source_type": m["source_type"],
                            "title": m["title"],
                            "snippet": m["snippet"],
                            "similarity_score": m["similarity_score"],
                        }
                        for m in all_matches
                    ],
                }, hud_events

            if name == "propose_incident_update":
                inc_id = str(args.get("incident_id", "")).strip()
                current = incident_interface.get_incident_by_id(inc_id)
                if not current:
                    return {"status": "not_found", "error": f"Incident {inc_id} not found"}, hud_events

                updates = {
                    k: args.get(k)
                    for k in (
                        "state",
                        "criticality",
                        "assignment_group",
                        "assigned_to",
                        "resolution",
                        "root_cause_analysis",
                    )
                    if args.get(k) is not None and str(args.get(k)).strip() != ""
                }
                reason = str(args.get("reason") or "").strip()
                worknote = str(args.get("worknote") or "").strip()

                # Enforce mandatory reason & worknote on EVERY incident update/change
                new_state = updates.get("state")
                missing = []
                if not reason:
                    missing.append("reason for the update/state change")
                if not worknote and not (new_state and new_state.lower() == "closed" and updates.get("resolution")):
                    missing.append("worknote or workaround")
                if new_state and new_state.lower() == "closed":
                    if not updates.get("resolution") and not worknote:
                        if "workaround note or resolution" not in missing:
                            missing.append("resolution summary")
                    elif not updates.get("resolution") and worknote:
                        updates["resolution"] = worknote

                if missing:
                    return {
                        "status": "missing_required_fields",
                        "incident_id": current["incident_id"],
                        "current_state": current["state"],
                        "requested_state": new_state or current["state"],
                        "missing_fields": missing,
                        "instruction": (
                            f"Do NOT propose yet. Politely ask the engineer to provide: "
                            f"{' and '.join(missing)} before updating the incident."
                        ),
                    }, hud_events

                proposal = audit_interface.build_proposal(
                    incident_id=inc_id,
                    updates=updates,
                    actor=self.actor,
                    reason=reason or "Voice Copilot proposed update",
                    worknote=worknote,
                )
                proposal_id = f"prop_{uuid.uuid4().hex[:8]}"
                proposal["proposal_id"] = proposal_id
                proposal["status"] = "PENDING"
                PROPOSAL_REGISTRY[proposal_id] = proposal

                hud_events.append({"type": "proposal_diff", "proposal": proposal})
                return {
                    "status": "pending_confirmation",
                    "proposal_id": proposal_id,
                    "incident_id": proposal["incident_id"],
                    "before": proposal["before"],
                    "after": proposal["after"],
                    "instruction": "Briefly state the proposed changes and ask for confirmation before committing.",
                }, hud_events

            if name == "add_incident_worknote":
                inc_id = str(args.get("incident_id", "")).strip()
                worknote = str(args.get("worknote", "")).strip()
                note_type = str(args.get("note_type") or "WORKNOTE").strip().upper()
                reason = str(args.get("reason") or "").strip() or None
                entry = incident_interface.add_worknote(
                    incident_id=inc_id,
                    worknote=worknote,
                    author=self.actor,
                    note_type=note_type,
                    reason=reason,
                )
                return {"status": "ok", "worknote": entry}, hud_events

            if name == "propose_create_incident":
                short_desc = str(args.get("short_description") or "").strip()
                if not short_desc:
                    return {
                        "status": "missing_required_fields",
                        "missing_fields": ["short_description"],
                        "instruction": "Ask the engineer for a brief problem summary before creating the incident.",
                    }, hud_events

                category = str(args.get("category") or "Software").strip()
                group_defaults = {
                    "Cloud": "Cloud Operations",
                    "Container": "Platform Engineering",
                    "DevOps": "DevOps Engineering",
                    "Software": "Application Engineering",
                }
                assignment_group = str(args.get("assignment_group") or group_defaults.get(category, "SRE Operations")).strip()
                crit = int(args.get("criticality") or 2)
                state = str(args.get("state") or "Open").strip()
                payload = {
                    "short_description": short_desc,
                    "description": str(args.get("description") or short_desc).strip(),
                    "category": category,
                    "subcategory": str(args.get("subcategory") or "Application").strip(),
                    "service": str(args.get("service") or "Platform").strip(),
                    "criticality": max(1, min(4, crit)),
                    "state": state,
                    "assignment_group": assignment_group,
                    "assigned_to": str(args.get("assigned_to") or self.actor).strip(),
                    "worknote": str(args.get("worknote") or "").strip() or None,
                }
                proposal_id = f"prop_{uuid.uuid4().hex[:8]}"
                proposal = {
                    "proposal_id": proposal_id,
                    "proposal_type": "CREATE",
                    "incident_id": "NEW TICKET",
                    "short_description": short_desc,
                    "actor": self.actor,
                    "reason": str(args.get("reason") or "New incident reported via Voice Copilot").strip(),
                    "before": {},
                    "after": {
                        "short_description": payload["short_description"],
                        "category": payload["category"],
                        "service": payload["service"],
                        "criticality": f"P{payload['criticality']}",
                        "state": payload["state"],
                        "assignment_group": payload["assignment_group"],
                    },
                    "payload": payload,
                    "status": "PENDING",
                }
                if payload["worknote"]:
                    proposal["after"]["worknote"] = payload["worknote"]
                PROPOSAL_REGISTRY[proposal_id] = proposal
                hud_events.append({"type": "proposal_diff", "proposal": proposal})
                return {
                    "status": "pending_confirmation",
                    "proposal_id": proposal_id,
                    "proposal_type": "CREATE",
                    "after": proposal["after"],
                    "instruction": "Briefly summarize the new incident details and ask the engineer to confirm creation.",
                }, hud_events

            if name == "propose_delete_incident":
                inc_id = str(args.get("incident_id", "")).strip()
                reason = str(args.get("reason") or "").strip()
                current = incident_interface.get_incident_by_id(inc_id)
                if not current:
                    return {"status": "not_found", "error": f"Incident {inc_id} not found"}, hud_events
                if not reason:
                    return {
                        "status": "missing_required_fields",
                        "incident_id": current["incident_id"],
                        "missing_fields": ["reason for deleting this incident"],
                        "instruction": "Ask the engineer for the reason before proposing deletion.",
                    }, hud_events

                proposal_id = f"prop_{uuid.uuid4().hex[:8]}"
                proposal = {
                    "proposal_id": proposal_id,
                    "proposal_type": "DELETE",
                    "incident_id": current["incident_id"],
                    "short_description": current["short_description"],
                    "actor": self.actor,
                    "reason": reason,
                    "before": {
                        "state": current["state"],
                        "short_description": current["short_description"],
                        "category": current.get("category"),
                        "service": current.get("service"),
                    },
                    "after": {
                        "status": "DELETE FROM DATABASE (Audit Rollback Available)",
                    },
                    "status": "PENDING",
                }
                PROPOSAL_REGISTRY[proposal_id] = proposal
                hud_events.append({"type": "proposal_diff", "proposal": proposal})
                return {
                    "status": "pending_confirmation",
                    "proposal_id": proposal_id,
                    "proposal_type": "DELETE",
                    "incident_id": current["incident_id"],
                    "short_description": current["short_description"],
                    "instruction": "Confirm with the engineer whether to permanently delete this incident.",
                }, hud_events

            if name == "commit_incident_update":
                proposal_id = str(args.get("proposal_id", "")).strip()
                return self.commit_by_id(proposal_id)

            if name == "rollback_incident_update":
                audit_id = int(args.get("audit_id"))
                reason = str(args.get("reason") or "Voice-requested rollback")
                return self.rollback_by_id(audit_id, reason=reason)

            if name == "get_recent_audits":
                limit = int(args.get("limit") or 5)
                audits = audit_interface.list_audit_logs(limit=limit)
                return {"status": "ok", "audits": audits}, hud_events

            return {"status": "error", "error": f"Unknown tool: {name}"}, hud_events

        except Exception as exc:
            logger.error(f"Error executing ITSM tool '{name}': {exc}")
            return {"status": "error", "error": str(exc)}, hud_events

    def commit_by_id(self, proposal_id: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """Commit a pending proposal_id and emit audit + dashboard stats refresh HUD events."""
        hud_events: List[Dict[str, Any]] = []
        proposal = PROPOSAL_REGISTRY.get(proposal_id)
        if not proposal:
            return {"status": "error", "error": f"Proposal '{proposal_id}' not found or expired."}, hud_events
        if proposal.get("status") != "PENDING":
            return {"status": "error", "error": f"Proposal '{proposal_id}' is already {proposal.get('status')}."}, hud_events

        audit_entry = audit_interface.commit_proposal(proposal, actor=self.actor)
        proposal["status"] = "COMMITTED"
        hud_events.append({"type": "proposal_resolved", "proposal_id": proposal_id, "status": "COMMITTED"})
        hud_events.append({"type": "audit", "entry": audit_entry})
        hud_events.append({"type": "stats_refresh"})
        return {"status": "committed", "audit_entry": audit_entry}, hud_events

    def reject_by_id(self, proposal_id: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """Discard a pending proposal_id without mutating PostgreSQL."""
        hud_events: List[Dict[str, Any]] = []
        proposal = PROPOSAL_REGISTRY.get(proposal_id)
        if not proposal:
            return {"status": "error", "error": f"Proposal '{proposal_id}' not found."}, hud_events
        proposal["status"] = "REJECTED"
        hud_events.append({"type": "proposal_resolved", "proposal_id": proposal_id, "status": "REJECTED"})
        return {"status": "rejected", "proposal_id": proposal_id}, hud_events

    def rollback_by_id(self, audit_id: int, reason: str = "User requested rollback") -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """Revert a committed audit_id to its before_data snapshot and emit HUD refresh events."""
        hud_events: List[Dict[str, Any]] = []
        rollback_entry = audit_interface.rollback_audit(audit_id=audit_id, actor=self.actor, reason=reason)
        hud_events.append({"type": "audit", "entry": rollback_entry, "rolled_back_audit_id": audit_id})
        hud_events.append({"type": "stats_refresh"})
        return {"status": "rolled_back", "rollback_entry": rollback_entry}, hud_events

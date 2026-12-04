import logging
import os
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

from database import (  # noqa: E402
    AuditInterface,
    ConversationInterface,
    IncidentInterface,
    UserInterface,
    VectorInterface,
    ensure_schema,
)
from gemini_client import CHAT_MODEL, EMBED_DIM, EMBED_MODEL, VERTEX_LOCATION, VOICE_MODEL  # noqa: E402
from itsm_tools import PROPOSAL_REGISTRY  # noqa: E402
from manager import Manager  # noqa: E402
from voice_ws import router as voice_router  # noqa: E402

# ============================================================
# 1. LOGGING CONFIGURATION (app.log)
# ============================================================
LOG_FILE = os.path.join(BASE_DIR, "app.log")
log_formatter = logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s]: %(message)s")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
if not root_logger.handlers:
    file_handler = logging.FileHandler(LOG_FILE, mode="a", encoding="utf-8")
    file_handler.setFormatter(log_formatter)
    file_handler.setLevel(logging.INFO)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(log_formatter)
    console_handler.setLevel(logging.INFO)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

logger = logging.getLogger("incident_backend.api")

# ---------- Initialize Core Services ---------------
manager = Manager()
vector_interface = VectorInterface()
conversation_interface = ConversationInterface()
user_interface = UserInterface()
incident_interface = IncidentInterface()
audit_interface = AuditInterface()


# ============================================================
# 2. FASTAPI APP INITIALIZATION & CORS
# ============================================================
app = FastAPI(
    title="SwarmOps Voice AI & Incident Operations API",
    description="Vertex AI (asia-south1) Voice & Agentic Incident Operations Platform",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(voice_router)


@app.on_event("startup")
def on_startup():
    try:
        ensure_schema()
    except Exception as exc:
        logger.warning(f"Startup DB schema check failed (ensure PostgreSQL is running): {exc}")


# ============================================================
# 3. TRANSACTION LOGGING MIDDLEWARE
# ============================================================
@app.middleware("http")
async def log_transactions(request: Request, call_next):
    start_time = time.time()
    client_ip = request.client.host if request.client else "unknown"
    method = request.method
    path = request.url.path
    query_params = str(request.query_params) if request.query_params else ""

    logger.info(f"[TRANSACTION START] {method} {path} | Params: {query_params} | Client: {client_ip}")
    try:
        response = await call_next(request)
        process_time_ms = round((time.time() - start_time) * 1000, 2)
        logger.info(
            f"[TRANSACTION END] {method} {path} | Status: {response.status_code} | "
            f"Duration: {process_time_ms}ms | Client: {client_ip}"
        )
        return response
    except Exception as exc:
        process_time_ms = round((time.time() - start_time) * 1000, 2)
        logger.error(
            f"[TRANSACTION ERROR] {method} {path} | Error: {str(exc)} | "
            f"Duration: {process_time_ms}ms | Client: {client_ip}"
        )
        raise


# ============================================================
# 4. REQUEST / RESPONSE SCHEMAS
# ============================================================
class ChatRequest(BaseModel):
    user_id: int = Field(default=1)
    question: str = Field(..., min_length=1)
    conversation_id: Optional[int] = None


class ChatResponse(BaseModel):
    user_id: int
    conversation_id: Optional[int] = None
    question: str
    answer: str
    route: str
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    latency_ms: int = 0
    telemetry: Dict[str, Any] = Field(default_factory=dict)
    timestamp: str


class ConversationCreateRequest(BaseModel):
    user_id: int
    title: str = Field(default="New Incident Session", min_length=1, max_length=120)


class ConversationRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class UserCreateRequest(BaseModel):
    user_name: str
    user_role: str = Field(default="User")
    user_pass: str


class LoginRequest(BaseModel):
    user_name: str
    password: str


class RollbackRequest(BaseModel):
    actor: str = Field(default="SRE Engineer")
    reason: str = Field(default="Rollback triggered from dashboard")


class ProposalActionRequest(BaseModel):
    actor: str = Field(default="SRE Engineer")


class IncidentCreateRequest(BaseModel):
    incident_id: Optional[str] = None
    short_description: str = Field(..., min_length=3)
    description: Optional[str] = None
    category: str = Field(default="Software")
    subcategory: str = Field(default="Application")
    service: str = Field(default="Platform")
    assignment_group: str = Field(default="SRE Operations")
    assigned_to: Optional[str] = None
    criticality: int = Field(default=3, ge=1, le=4)
    state: str = Field(default="Open")
    resolution: Optional[str] = None
    root_cause_analysis: Optional[str] = None
    worknote: Optional[str] = None
    actor: str = Field(default="SRE Engineer")


class IncidentUpdateRequest(BaseModel):
    short_description: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    subcategory: Optional[str] = None
    service: Optional[str] = None
    assignment_group: Optional[str] = None
    assigned_to: Optional[str] = None
    criticality: Optional[int] = Field(default=None, ge=1, le=4)
    state: Optional[str] = None
    resolution: Optional[str] = None
    root_cause_analysis: Optional[str] = None
    reason: Optional[str] = None
    worknote: Optional[str] = None
    actor: str = Field(default="SRE Engineer")


class WorknoteCreateRequest(BaseModel):
    worknote: str = Field(..., min_length=1)
    note_type: str = Field(default="WORKNOTE")
    reason: Optional[str] = None
    author: str = Field(default="SRE Engineer")


# ============================================================
# 5. API ENDPOINTS
# ============================================================
@app.get("/", tags=["Health"])
@app.get("/api/health", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "service": "SwarmOps Voice AI API",
        "version": "2.0.0",
        "region": VERTEX_LOCATION,
        "voice_model": VOICE_MODEL,
        "chat_model": CHAT_MODEL,
        "embed_model": EMBED_MODEL,
        "embed_dim": EMBED_DIM,
        "timestamp": datetime.now().isoformat(),
    }


@app.post("/api/chat", response_model=ChatResponse, tags=["Chat"])
def chat_endpoint(request: ChatRequest):
    """Run unified text chat turn, measure latency_ms, return top-3 citations, and persist."""
    try:
        t0 = time.perf_counter()
        conv_id = request.conversation_id
        if conv_id is None:
            conv = conversation_interface.get_or_create_default_conversation(request.user_id)
            conv_id = int(conv["conversation_id"])
        answer, route, citations = manager.chat(
            user_id=request.user_id,
            question=request.question,
            conversation_id=conv_id,
        )
        latency_ms = max(1, round((time.perf_counter() - t0) * 1000))
        return ChatResponse(
            user_id=request.user_id,
            conversation_id=conv_id,
            question=request.question,
            answer=answer,
            route=route,
            citations=citations[:3],
            latency_ms=latency_ms,
            telemetry={"type": "telemetry", "latency_ms": latency_ms},
            timestamp=datetime.now().isoformat(),
        )
    except Exception as e:
        logger.error(f"Error in chat endpoint: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while processing your request: {str(e)}",
        )


@app.get("/api/conversations/{user_id}", tags=["Conversations"])
def list_user_conversations(user_id: int):
    """List all saved conversations for a user, auto-creating one if none exist."""
    try:
        convs = conversation_interface.list_conversations(user_id)
        if not convs:
            convs = [conversation_interface.get_or_create_default_conversation(user_id)]
        return {"user_id": user_id, "conversations": convs}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list conversations: {str(e)}")


@app.post("/api/conversations", tags=["Conversations"])
def create_user_conversation(request: ConversationCreateRequest):
    """Create a new conversation session for a user."""
    try:
        conv = conversation_interface.create_conversation(user_id=request.user_id, title=request.title)
        return {"status": "success", "conversation": conv}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create conversation: {str(e)}")


@app.patch("/api/conversations/{conversation_id}", tags=["Conversations"])
def rename_user_conversation(conversation_id: int, request: ConversationRenameRequest):
    """Rename an existing conversation session."""
    try:
        updated = conversation_interface.rename_conversation(conversation_id=conversation_id, title=request.title)
        if not updated:
            raise HTTPException(status_code=404, detail=f"Conversation {conversation_id} not found")
        return {"status": "success", "conversation": updated}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to rename conversation: {str(e)}")


@app.delete("/api/conversations/{conversation_id}", tags=["Conversations"])
def delete_user_conversation(conversation_id: int):
    """Delete a conversation session and its stored messages."""
    try:
        deleted = conversation_interface.delete_conversation(conversation_id=conversation_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Conversation {conversation_id} not found")
        return {"status": "deleted", "conversation_id": conversation_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete conversation: {str(e)}")


@app.get("/api/conversations/{conversation_id}/messages", tags=["Conversations"])
def get_conversation_messages(conversation_id: int, limit: int = 100):
    """Retrieve unified text + voice message history for a specific conversation."""
    try:
        messages = conversation_interface.get_last_messages(
            user_id=0, limit=limit, conversation_id=conversation_id
        )
        return {"conversation_id": conversation_id, "count": len(messages), "messages": messages}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch conversation messages: {str(e)}")


@app.get("/api/history/{user_id}", tags=["Conversation History"])
def get_chat_history(user_id: int, limit: int = 50, conversation_id: Optional[int] = None):
    try:
        messages = conversation_interface.get_last_messages(
            user_id=user_id, limit=limit, conversation_id=conversation_id
        )
        return {"user_id": user_id, "count": len(messages), "messages": messages}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch conversation history: {str(e)}")


@app.delete("/api/history/{user_id}", tags=["Conversation History"])
def clear_chat_history(user_id: int, conversation_id: Optional[int] = None):
    try:
        conversation_interface.clear_history(user_id=user_id, conversation_id=conversation_id)
        return {"status": "success", "message": "Cleared conversation history"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear conversation history: {str(e)}")


@app.post("/api/auth/demo", tags=["Auth"])
def demo_login():
    """One-click login for hackathon reviewers using the seeded Demo Reviewer account."""
    try:
        user = user_interface.get_or_create_demo_user()
        return {"status": "success", "message": "Demo Reviewer login successful", "user": user}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Demo login failed: {str(e)}")


@app.post("/api/auth/login", tags=["Auth"])
def login(request: LoginRequest):
    user = user_interface.authenticate_user(user_name=request.user_name, password=request.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    return {"status": "success", "message": "Login successful", "user": user}


@app.post("/api/auth/signup", tags=["Auth"])
def signup(request: UserCreateRequest):
    try:
        user_info = user_interface.insert_user(
            user_name=request.user_name,
            user_role=request.user_role,
            password=request.user_pass,
        )
        return {"status": "success", "message": "User account created successfully", "user": user_info}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not create user: {str(e)}")


@app.get("/api/incidents/stats", tags=["Incidents"])
def get_incident_stats():
    try:
        return incident_interface.get_stats()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/incidents", tags=["Incidents"])
def get_incidents_by_state(state: Optional[str] = None):
    try:
        incidents = incident_interface.get_incidents_by_state(state=state)
        return {"state": state or "all", "count": len(incidents), "incidents": incidents}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/incidents/search", tags=["Incidents"])
def search_incidents_endpoint(q: str = "", limit: int = 15):
    """Search incidents by incident number (e.g. INC20260465) or short description."""
    try:
        matches = incident_interface.search_incidents(query=q, limit=limit)
        return {"query": q, "count": len(matches), "incidents": matches}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/incidents/{incident_id}", tags=["Incidents"])
def get_incident_detail(incident_id: str):
    """Fetch incident details along with its worknotes across all states."""
    incident = incident_interface.get_incident_by_id(incident_id=incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    incident["worknotes"] = incident_interface.get_worknotes(incident["incident_id"])
    return incident


@app.post("/api/incidents", tags=["Incidents"])
def create_incident_manual(request: IncidentCreateRequest):
    """Manually create a new incident ticket, embed in 768d pgvector, and log optional worknote."""
    try:
        created = incident_interface.create_incident(request.model_dump(), actor=request.actor)
        created["worknotes"] = incident_interface.get_worknotes(created["incident_id"])
        return {"status": "created", "incident": created}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create incident: {str(e)}")


@app.put("/api/incidents/{incident_id}", tags=["Incidents"])
def update_incident_manual(incident_id: str, request: IncidentUpdateRequest):
    """Manually update an incident with mandatory reason/worknote enforcement on state changes."""
    current = incident_interface.get_incident_by_id(incident_id)
    if not current:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    updates = {
        k: v
        for k, v in request.model_dump().items()
        if k not in {"reason", "worknote", "actor"} and v is not None
    }
    reason = (request.reason or "").strip()
    worknote = (request.worknote or "").strip()
    new_state = updates.get("state")

    if not reason:
        raise HTTPException(status_code=400, detail="Reason is mandatory when updating or changing an incident.")
    if new_state and new_state.lower() == "closed":
        if not (updates.get("resolution") or "").strip() and not worknote:
            raise HTTPException(
                status_code=400,
                detail="Workaround note or resolution is mandatory when closing an incident.",
            )
        if not (updates.get("resolution") or "").strip() and worknote:
            updates["resolution"] = worknote
    elif not worknote:
        raise HTTPException(
            status_code=400,
            detail="Worknote is mandatory when updating or changing an incident.",
        )

    try:
        proposal = audit_interface.build_proposal(
            incident_id=current["incident_id"],
            updates=updates,
            actor=request.actor,
            reason=reason or "Manual dashboard update",
            worknote=worknote,
        )
        audit_entry = audit_interface.commit_proposal(proposal, actor=request.actor)
        updated = incident_interface.get_incident_by_id(current["incident_id"])
        updated["worknotes"] = incident_interface.get_worknotes(current["incident_id"])
        return {"status": "updated", "incident": updated, "audit_entry": audit_entry}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update incident: {str(e)}")


@app.delete("/api/incidents/{incident_id}", tags=["Incidents"])
def delete_incident_manual(incident_id: str):
    """Manually delete an incident ticket and remove its KB embedding."""
    try:
        deleted = incident_interface.delete_incident(incident_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        return {"status": "deleted", "incident_id": incident_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete incident: {str(e)}")


@app.get("/api/incidents/{incident_id}/worknotes", tags=["Incidents"])
def list_incident_worknotes(incident_id: str):
    """List common worknotes and state-change notes for an incident."""
    try:
        notes = incident_interface.get_worknotes(incident_id)
        return {"incident_id": incident_id, "count": len(notes), "worknotes": notes}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/incidents/{incident_id}/worknotes", tags=["Incidents"])
def add_incident_worknote_endpoint(incident_id: str, request: WorknoteCreateRequest):
    """Add a worknote or workaround to an incident in any state."""
    try:
        entry = incident_interface.add_worknote(
            incident_id=incident_id,
            worknote=request.worknote,
            author=request.author,
            note_type=request.note_type,
            reason=request.reason,
        )
        return {"status": "created", "worknote": entry}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/kb/search", tags=["Knowledge Base"])
def search_kb(query: str, top_k: int = 3):
    try:
        citations, _ = vector_interface.search_kb_chunks_balanced(
            query=query, limit=min(max(1, top_k), 6), similarity_threshold=0.20
        )
        return {"query": query, "count": len(citations), "results": citations}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/audit", tags=["Audit & Rollback"])
def list_audit_entries(limit: int = 25):
    try:
        entries = audit_interface.list_audit_logs(limit=limit)
        return {"count": len(entries), "audits": entries}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/audit/{audit_id}/rollback", tags=["Audit & Rollback"])
def rollback_audit_entry(audit_id: int, request: RollbackRequest):
    try:
        rollback_row = audit_interface.rollback_audit(
            audit_id=audit_id,
            actor=request.actor,
            reason=request.reason,
        )
        return {"status": "rolled_back", "entry": rollback_row}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/proposals/{proposal_id}/approve", tags=["Audit & Rollback"])
def approve_proposal_rest(proposal_id: str, request: ProposalActionRequest):
    proposal = PROPOSAL_REGISTRY.get(proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found")
    if proposal.get("status") != "PENDING":
        raise HTTPException(status_code=400, detail=f"Proposal '{proposal_id}' is already {proposal.get('status')}")
    try:
        entry = audit_interface.commit_proposal(proposal, actor=request.actor)
        proposal["status"] = "COMMITTED"
        return {"status": "committed", "entry": entry}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/logs", tags=["System Logs"])
def get_recent_logs(lines: int = 50):
    if not os.path.exists(LOG_FILE):
        return {"logs": [], "message": "Log file app.log does not exist yet."}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        all_lines = f.readlines()
    return {
        "log_file": LOG_FILE,
        "total_lines": len(all_lines),
        "logs": [line.strip() for line in all_lines[-lines:]],
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=3000, reload=True)

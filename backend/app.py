import logging
import os
import time
from datetime import datetime
from typing import Optional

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
    SQLInterface,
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
sql_interface = SQLInterface()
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


class ChatResponse(BaseModel):
    user_id: int
    question: str
    answer: str
    route: str
    timestamp: str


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
    try:
        answer, route = manager.chat(user_id=request.user_id, question=request.question)
        return ChatResponse(
            user_id=request.user_id,
            question=request.question,
            answer=answer,
            route=route,
            timestamp=datetime.now().isoformat(),
        )
    except Exception as e:
        logger.error(f"Error in chat endpoint: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while processing your request: {str(e)}",
        )


@app.get("/api/history/{user_id}", tags=["Conversation History"])
def get_chat_history(user_id: int, limit: int = 20):
    try:
        messages = conversation_interface.get_last_messages(user_id=user_id, limit=limit)
        return {"user_id": user_id, "count": len(messages), "messages": messages}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch conversation history: {str(e)}")


@app.delete("/api/history/{user_id}", tags=["Conversation History"])
def clear_chat_history(user_id: int):
    try:
        conversation_interface.clear_history(user_id=user_id)
        return {"status": "success", "message": f"Cleared all conversation history for user_id={user_id}"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear conversation history: {str(e)}")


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


@app.get("/api/incidents/{incident_id}", tags=["Incidents"])
def get_incident_detail(incident_id: str):
    incident = incident_interface.get_incident_by_id(incident_id=incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    return incident


@app.get("/api/kb/search", tags=["Knowledge Base"])
def search_kb(query: str, top_k: int = 5):
    try:
        results = vector_interface.search_kb_chunks(query=query, top_k=top_k, similarity_threshold=0.35)
        return {"query": query, "count": len(results), "results": results}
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
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)

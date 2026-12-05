# SwarmOps — Voice-First Incident Copilot

Built for the **Build with Gemini: Shape What's Next** hackathon, **SwarmOps** is an operational dashboard and voice/text copilot for SRE and infrastructure teams.

When a production outage hits, on-call engineers spend too much time bouncing between ticket queues, old postmortems, and runbooks just to answer basic questions or update a ticket. SwarmOps puts live incident telemetry, semantic runbook lookup, database analytics, and ticket updates into one place—driven either by natural speech (with barge-in) or typed chat.

Everything runs on **Google Cloud Vertex AI (`asia-south1` / Mumbai)** paired with **PostgreSQL 16 + `pgvector` (768-dim)**:
- **Live Voice (`gemini-3.8-live`)**: Full-duplex 16kHz PCM16 mic input and 24kHz PCM16 audio output over WebSockets, tuned for **English, Hinglish, and Tanglish** (`en-IN`).
- **Text & SQL Routing (`gemini-3.5-flash`)**: Fast text turns, follow-up resolution, and read-only SQL analytics against live tickets.
- **Semantic Knowledge Base (`gemini-embedding-001`)**: 768-dimensional vector search across past incident resolutions and SRE runbooks (`incident.kb_chunks`).

> Live hackathon deployment referenced during setup: `https://34-180-62-68.sslip.io/`

---

## System Architecture (High-Level Design)

![SwarmOps High-Level System Architecture](docs/system_design.png)

### How the pieces talk to each other
1. **Browser (`frontend/`, React 19 + Vite)**: Captures microphone audio at 16kHz PCM16 using an `AudioWorklet` (`voiceAudio.js` + `pcm-processor.js`) and streams binary frames over `/ws/voice`. Incoming 24kHz PCM16 audio plays through an `AudioContext` jitter queue, while JSON frames update transcripts, response latency (`ms`), barge-in counts, pgvector citations, and approval cards in real time.
2. **Reverse Proxy (`frontend/nginx.conf`)**: Serves the production SPA on port `80` and forwards `/api/` REST calls and `/ws/` WebSocket upgrades to the FastAPI container. On the GCP VM, HTTPS (`443`) sits in front so Chrome allows microphone access over the public internet.
3. **Backend (`backend/`, FastAPI + Uvicorn on `:3000`)**: Bridges the browser WebSocket directly to Vertex AI Live in `asia-south1`, persists every voice and text turn to PostgreSQL, executes governed ITSM tools, and exposes CRUD endpoints.
4. **Database (`database/`, PostgreSQL 16 + `pgvector` on `:5432`)**: Holds `532` incidents, `540` 768-dim KB vector rows (SOP manuals + resolved incidents), worknotes, immutable JSONB audit records, and multi-session conversations.

---

## Low-Level Design (Audio Pipeline, Governed Tools & Schema)

![SwarmOps Low-Level Design](docs/lld_design.png)

### Key engineering choices inside the codebase
- **Zero-latency barge-in (`backend/voice_ws.py` + `frontend/src/utils/voiceAudio.js`)**: Two concurrent async tasks (`browser_to_gemini` and `gemini_to_browser`) keep audio flowing in both directions. When you interrupt mid-sentence, Gemini emits an interruption event and the backend sends `{"type": "clear_audio"}` so the browser flushes its queued speaker buffers right away and increments the live Barge-In counter.
- **Unified Voice + Text history (`conversation.conversations` & `conversation.messages`)**: Voice transcripts and text prompts live in the same conversation thread, persisted in PostgreSQL with their exact source (`voice` vs `text`) and intent route (`SQL`, `VECTOR`, `ACTION`, `FOLLOW_UP`, `GENERAL`). Users can create, rename, and switch between separate sessions.
- **Proposal-before-mutation governance (`backend/itsm_tools.py`)**: Creating, updating, or closing a ticket through voice or chat never mutates the database silently. Tools emit a dry-run diff (`proposal_diff`) first, require a reason and worknote on every state change (plus a workaround/resolution when moving to `Closed`), and log every committed change into `incident.incident_audit` with a **1-click Rollback** button in the UI.
- **Balanced 768d Citations (`backend/database.py`)**: Both voice tool calls and text vector lookups push up to 3 top matches (blending `SOP` manuals and historical `INCIDENT` tickets) into the right-hand citations panel and keep them visible until a newer search replaces them.

---

## Database Layout (`incident_db`)

| Schema | Tables | Purpose |
| :--- | :--- | :--- |
| `identity` | `users` | Login accounts and the one-click `Demo Reviewer` account |
| `conversation` | `conversations`, `messages` | Named chat sessions storing shared voice + text turns and routing tags |
| `incident` | `incidents`, `kb_chunks`, `incident_worknotes`, `incident_audit` | `532` tickets (dated through Dec 6, 2026), `540` 768d vector chunks, common worknotes across all states, and before/after JSONB audit logs for rollback |

---

## Quick Demo Controls in the UI

- **Demo Reviewer Login**: One-click button on the login screen signs in automatically and starts a 6-step guided walkthrough of the workspace.
- **`Alt + M` Shortcut**: Starts the live voice session or toggles microphone mute/unmute from anywhere in the dashboard.
- **Header Incident Search**: Jump straight to any ticket by ID (for example `INC20260465`) or keyword.
- **Manual CRUD + Common Worknotes**: Create tickets directly with `+ New Incident`, or open any ticket to edit fields, add worknotes in any state, or inspect its audit trail.

---

## Running Locally

### Option 1: Docker Compose (Recommended)
Ensure you have authenticated your machine with Google Cloud ADC (`gcloud auth application-default login`) so the backend container can call Vertex AI in `asia-south1`.

```bash
# If starting fresh and restoring the included 532-ticket snapshot:
docker volume create incident_db_data
docker compose build
docker compose up -d
```

To load the full database snapshot (`532` incidents, `540` KB vectors, worknotes, audits, and conversations) into `inc_database`:

```bash
docker cp ./database/snapshots/incident_db_snapshot.dump inc_database:/tmp/incident_db_snapshot.dump
docker exec inc_database pg_restore -U postgres -d incident_db --clean --if-exists --no-owner --no-privileges /tmp/incident_db_snapshot.dump
docker exec inc_database rm -f /tmp/incident_db_snapshot.dump
```

Open `http://localhost` (note: port `80` serves HTTP; Chrome allows microphone capture on `localhost`).

### Option 2: Run Frontend & Backend Directly (Dev Mode)

1. Start PostgreSQL + pgvector only:
   ```bash
   docker compose up -d database
   ```
2. Start the FastAPI backend (`:3000`):
   ```bash
   cd backend
   pip install -r requirements.txt
   uvicorn app:app --host 0.0.0.0 --port 3000 --reload
   ```
3. Start the Vite frontend (`:8000`, proxies `/api` and `/ws` to `:3000`):
   ```bash
   cd frontend
   npm install
   npm run dev
   ```

---

## Deploying to GCP (`asia-south1`)

Infrastructure provisioning and application code delivery are intentionally kept separate:
- **`terraform/`** sets up GCP APIs, `swarmops-vm-sa` (with `roles/aiplatform.user` so the VM talks to Vertex AI without service account key files), static IP, firewalls (`80`, `443`, `22`), and an `e2-standard-2` Ubuntu 24.04 VM pre-installed with Docker.
- **GitHub Actions** syncs the codebase and `database/snapshots/incident_db_snapshot.dump` to `/opt/swarmops` on push, rebuilds the containers, and safely restores the snapshot on first boot without overwriting tickets created later.
- **HTTPS (`443`)**: Reverse-proxied in front of Nginx so browsers trust `getUserMedia` and `AudioWorklet` for Live Voice on a public domain.

Full step-by-step setup commands, `.gitignore` notes, and workflow YAML live in [road_map.txt](road_map.txt), and schema/API specs are documented in [project_details.txt](project_details.txt).

---

## Project Structure

```text
.
├── backend/                  # FastAPI REST + /ws/voice WebSocket bridge & Vertex AI tools
│   ├── app.py                # API routes, CORS, proposal commit, logging middleware
│   ├── voice_ws.py           # Full-duplex audio + telemetry WebSocket loop
│   ├── manager.py            # Query intent classifier (SQL / VECTOR / ACTION / FOLLOW_UP)
│   ├── itsm_tools.py         # 11 governed ITSM & rollback tools for Gemini Live
│   ├── gemini_client.py      # Vertex AI SDK wrapper pinned to asia-south1
│   ├── database.py           # PostgreSQL connection pool, CRUD, pgvector search & audit
│   └── Dockerfile
├── frontend/                 # React 19 + Vite UI, AudioWorklet capture/playback & Nginx proxy
│   ├── public/pcm-processor.js
│   ├── src/
│   ├── nginx.conf            # /api and /ws WebSocket proxy -> backend:3000
│   └── Dockerfile
├── database/
│   ├── init.sql              # Schemas, tables, indexes, and pgvector setup
│   ├── snapshots/            # Portable .dump and .sql snapshots with all 532 incidents
│   └── Dockerfile
├── docs/
│   ├── system_design.png     # High-level system architecture diagram
│   └── lld_design.png        # Low-level component, audio & DB schema diagram
```

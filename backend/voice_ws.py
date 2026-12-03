import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from google.genai import types

from gemini_client import VERTEX_LOCATION, VOICE_MODEL, get_genai_client
from itsm_tools import ITSMToolExecutor, get_voice_tool_declarations

logger = logging.getLogger("incident_backend.voice_ws")

router = APIRouter()

VOICE_SYSTEM_INSTRUCTION = """
You are SwarmOps Voice Commander, a real-time Site Reliability Engineering (SRE) and ITSM incident copilot running on Gemini Live in asia-south1.

Core Rules:
1. Speak concisely and naturally for voice playback (short, clear sentences; no raw markdown tables, asterisks, or code blocks).
2. Always ground operational facts in tools:
   - Use `get_incident_stats` or `query_incidents_sql` for ticket counts and filters.
   - Use `lookup_incident` for a specific incident ID (e.g. INC20260465).
   - Use `search_knowledge_base` for troubleshooting steps, SOP runbooks, or similar past incidents—always cite exact SOP IDs (e.g. SOP-K8S-01) or Incident IDs.
3. Two-Phase Safe Ticket Updates:
   - Whenever the user asks to update, reassign, reprioritize, or close an incident, NEVER mutate directly without confirmation.
   - First call `propose_incident_update`, concisely state the exact Before -> After change, and ask the engineer to confirm ("Should I apply this update?").
   - Only call `commit_incident_update` after the engineer explicitly confirms.
4. Rollbacks:
   - If the engineer asks to undo or roll back a change, check `get_recent_audits` if needed and call `rollback_incident_update`.
""".strip()


class VoiceTurnState:
    """Tracks per-turn timing and barge-in counts to compute first-audio latency_ms."""

    def __init__(self) -> None:
        self.last_user_activity_ts: Optional[float] = None
        self.turn_first_audio_emitted: bool = False
        self.barge_in_count: int = 0

    def mark_user_input(self) -> None:
        """Record timestamp of latest incoming audio chunk before the model's first audio reply."""
        if not self.turn_first_audio_emitted:
            self.last_user_activity_ts = time.perf_counter()

    def mark_tool_done(self) -> None:
        """Reset turn timer after tool execution completes so latency measures synthesis time."""
        self.last_user_activity_ts = time.perf_counter()
        self.turn_first_audio_emitted = False

    def pop_latency_ms(self) -> Optional[int]:
        """Return elapsed milliseconds on the first audio chunk of a turn, or None thereafter."""
        if self.turn_first_audio_emitted:
            return None
        self.turn_first_audio_emitted = True
        if self.last_user_activity_ts is None:
            return None
        return max(1, int((time.perf_counter() - self.last_user_activity_ts) * 1000))

    def reset_turn(self) -> None:
        """Clear per-turn audio latency state on turn completion or barge-in interruption."""
        self.turn_first_audio_emitted = False
        self.last_user_activity_ts = None


@router.websocket("/ws/voice")
async def voice_websocket(
    websocket: WebSocket,
    user_id: int = 1,
    user_name: str = "SRE Engineer",
):
    """Bridge full-duplex 16kHz/24kHz PCM16 audio and Telemetry HUD JSON between React and Gemini Live."""
    await websocket.accept()
    ws_send_lock = asyncio.Lock()
    state = VoiceTurnState()
    tool_executor = ITSMToolExecutor(actor=user_name)

    async def send_json(payload: Dict[str, Any]) -> None:
        async with ws_send_lock:
            await websocket.send_text(json.dumps(payload))

    async def send_bytes(data: bytes) -> None:
        async with ws_send_lock:
            await websocket.send_bytes(data)

    await send_json(
        {
            "type": "session_status",
            "status": "connecting",
            "model": VOICE_MODEL,
            "region": VERTEX_LOCATION,
            "user_id": user_id,
        }
    )

    try:
        client = get_genai_client(VERTEX_LOCATION)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            temperature=0.2,
            system_instruction=types.Content(parts=[types.Part(text=VOICE_SYSTEM_INSTRUCTION)]),
            tools=get_voice_tool_declarations(),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede")
                )
            ),
        )

        async with client.aio.live.connect(model=VOICE_MODEL, config=config) as session:
            logger.info(f"Gemini Live session established: model={VOICE_MODEL}, region={VERTEX_LOCATION}, user={user_name}")
            await send_json(
                {
                    "type": "session_status",
                    "status": "connected",
                    "model": VOICE_MODEL,
                    "region": VERTEX_LOCATION,
                }
            )

            async def browser_to_gemini() -> None:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        break

                    if message.get("bytes") is not None:
                        pcm_bytes = message["bytes"]
                        if pcm_bytes:
                            state.mark_user_input()
                            await session.send_realtime_input(
                                audio=types.Blob(data=pcm_bytes, mime_type="audio/pcm;rate=16000")
                            )
                    elif message.get("text") is not None:
                        try:
                            data = json.loads(message["text"])
                        except json.JSONDecodeError:
                            continue

                        msg_type = data.get("type")
                        if msg_type == "text_input":
                            text = str(data.get("text", "")).strip()
                            if text:
                                state.reset_turn()
                                state.last_user_activity_ts = time.perf_counter()
                                await send_json(
                                    {"type": "transcript", "role": "user", "text": text, "finished": True}
                                )
                                await session.send_client_content(
                                    turns=types.Content(role="user", parts=[types.Part(text=text)]),
                                    turn_complete=True,
                                )
                        elif msg_type == "audio_stream_end":
                            await session.send_realtime_input(audio_stream_end=True)
                        elif msg_type == "approve_proposal":
                            proposal_id = str(data.get("proposal_id", ""))
                            result, events = await asyncio.to_thread(tool_executor.commit_by_id, proposal_id)
                            for ev in events:
                                await send_json(ev)
                            await session.send_client_content(
                                turns=types.Content(
                                    role="user",
                                    parts=[
                                        types.Part(
                                            text=f"[UI Action] Engineer clicked Approve for proposal {proposal_id}. Result: {json.dumps(result)}. Briefly confirm this in one short sentence."
                                        )
                                    ],
                                ),
                                turn_complete=True,
                            )
                        elif msg_type == "reject_proposal":
                            proposal_id = str(data.get("proposal_id", ""))
                            result, events = await asyncio.to_thread(tool_executor.reject_by_id, proposal_id)
                            for ev in events:
                                await send_json(ev)
                            await session.send_client_content(
                                turns=types.Content(
                                    role="user",
                                    parts=[
                                        types.Part(
                                            text=f"[UI Action] Engineer rejected proposal {proposal_id}. Acknowledge briefly."
                                        )
                                    ],
                                ),
                                turn_complete=True,
                            )
                        elif msg_type == "rollback_audit":
                            audit_id = int(data.get("audit_id"))
                            result, events = await asyncio.to_thread(
                                tool_executor.rollback_by_id, audit_id, "HUD Rollback button clicked"
                            )
                            for ev in events:
                                await send_json(ev)
                            await session.send_client_content(
                                turns=types.Content(
                                    role="user",
                                    parts=[
                                        types.Part(
                                            text=f"[UI Action] Engineer rolled back audit #{audit_id}. Result: {json.dumps(result)}. Confirm briefly."
                                        )
                                    ],
                                ),
                                turn_complete=True,
                            )

            async def gemini_to_browser() -> None:
                while True:
                    async for response in session.receive():
                        server_content = response.server_content
                        if server_content:
                            if server_content.interrupted:
                                state.barge_in_count += 1
                                state.reset_turn()
                                await send_json({"type": "clear_audio"})
                                await send_json(
                                    {
                                        "type": "barge_in",
                                        "count": state.barge_in_count,
                                        "timestamp": time.time(),
                                    }
                                )

                            if server_content.input_transcription and server_content.input_transcription.text:
                                await send_json(
                                    {
                                        "type": "transcript",
                                        "role": "user",
                                        "text": server_content.input_transcription.text,
                                        "finished": bool(server_content.input_transcription.finished),
                                    }
                                )

                            if server_content.output_transcription and server_content.output_transcription.text:
                                await send_json(
                                    {
                                        "type": "transcript",
                                        "role": "assistant",
                                        "text": server_content.output_transcription.text,
                                        "finished": bool(server_content.output_transcription.finished),
                                    }
                                )

                            if server_content.model_turn and server_content.model_turn.parts:
                                for part in server_content.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        latency_ms = state.pop_latency_ms()
                                        if latency_ms is not None:
                                            await send_json({"type": "latency_ms", "ms": latency_ms})
                                        await send_bytes(part.inline_data.data)

                            if server_content.turn_complete:
                                state.reset_turn()
                                await send_json({"type": "turn_complete"})

                        tool_call = response.tool_call
                        if tool_call and tool_call.function_calls:
                            fn_names = [fc.name for fc in tool_call.function_calls]
                            await send_json({"type": "tool_status", "status": "running", "tools": fn_names})

                            function_responses = []
                            for fc in tool_call.function_calls:
                                result, hud_events = await asyncio.to_thread(
                                    tool_executor.execute, fc.name, fc.args or {}
                                )
                                for ev in hud_events:
                                    await send_json(ev)
                                function_responses.append(
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fc.name,
                                        response=result,
                                    )
                                )

                            state.mark_tool_done()
                            await send_json({"type": "tool_status", "status": "done", "tools": fn_names})
                            await session.send_tool_response(function_responses=function_responses)

            task_a = asyncio.create_task(browser_to_gemini())
            task_b = asyncio.create_task(gemini_to_browser())
            done, pending = await asyncio.wait(
                {task_a, task_b},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            for d in done:
                exc = d.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc

    except WebSocketDisconnect:
        logger.info("Voice WebSocket disconnected by client")
    except Exception as exc:
        logger.error(f"Voice WebSocket error: {exc}")
        try:
            await send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass

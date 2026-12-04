import asyncio
import audioop
import json
import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from google.genai import types

from database import ConversationInterface
from gemini_client import VERTEX_LOCATION, VOICE_MODEL, get_genai_client
from itsm_tools import ITSMToolExecutor, get_voice_tool_declarations

logger = logging.getLogger("incident_backend.voice_ws")

router = APIRouter()
conversation_interface = ConversationInterface()

VOICE_SYSTEM_INSTRUCTION = """
You are SwarmOps Voice Commander, a real-time Site Reliability Engineering (SRE) and ITSM incident copilot running on Gemini Live in asia-south1.

Core Rules:
1. Strict Language Policy (ONLY English, Hinglish, or Tanglish):
   - You MUST ONLY understand and respond in English, Hinglish (Hindi-English mix), or Tanglish (Tamil-English mix).
   - NEVER switch to, transcribe, or respond in Spanish, French, Portuguese, German, or any other foreign language—even if background noise resembles another language.
   - If audio is unclear, reply briefly in clear English and ask the engineer to repeat.
2. Concise, Non-Repetitive Speech:
   - Keep every spoken reply short and natural (2 to 4 brief sentences maximum, under 30 seconds).
   - When summarizing a long incident description or SOP, explain ONLY the core problem and next action in your own words.
   - NEVER read long raw logs or descriptions verbatim, and NEVER repeat a sentence or phrase you already spoke.
3. Always ground operational facts in tools:
   - Use `get_incident_stats` or `query_incidents_sql` for ticket counts and filters.
   - Use `lookup_incident` for a specific incident ID (e.g. INC20260465).
   - Use `search_knowledge_base` for troubleshooting steps, SOP runbooks, or similar past incidents—always cite exact SOP IDs (e.g. SOP-K8S-01) or Incident IDs.
   - When asked "Is there any incident related to X?" or "How many incidents are related to X failure?", call `search_knowledge_base` (alongside `query_incidents_sql` if a count is also requested) so similar historical tickets and SOPs are surfaced.
4. Mandatory Incident Creation, Update, Delete & Closure Governance:
   - To create a NEW incident, call `propose_create_incident` with the problem summary, category/service, criticality, and optional worknote, summarize it briefly, and call `commit_incident_update` after confirmation.
   - To DELETE an incident (e.g., created by mistake), collect the `reason` if not given, call `propose_delete_incident`, confirm briefly with the engineer, and call `commit_incident_update` once confirmed.
   - Whenever the user asks to update or change ANY existing incident field (state, criticality, assignee, assignment group, or details), you MUST collect BOTH:
     (a) a `reason` for the change/update, AND
     (b) a `worknote` / workaround note (plus `resolution` when closing to `Closed`).
   - If the engineer missed giving the `reason`, `worknote`, or closure `resolution`, DO NOT guess or fabricate one—politely ask the engineer for those missing details before proposing the update.
   - Always call `propose_incident_update` first, briefly summarize the Before -> After diff, and wait for explicit confirmation before calling `commit_incident_update`.
5. Worknotes & Rollbacks:
   - Use `add_incident_worknote` whenever the user wants to log a progress note or workaround in any state without changing the ticket state.
   - If the engineer asks to undo or roll back a change, check `get_recent_audits` if needed and call `rollback_incident_update`.
""".strip()


class VoiceTurnState:
    """Tracks per-turn timing, barge-in counts, and streaming transcript buffers."""

    def __init__(self) -> None:
        self.last_user_activity_ts: Optional[float] = None
        self.turn_first_audio_emitted: bool = False
        self.barge_in_count: int = 0
        self.user_buf: List[str] = []
        self.assistant_buf: List[str] = []
        self.audio_chunks_in_turn: int = 0
        self.current_turn_route: str = "GENERAL"
        self.current_turn_source: str = "voice"

    def record_tool_route(self, tool_names: List[str]) -> str:
        """Determine semantic route badge for the current turn from executed ITSM tools."""
        action_tools = {
            "propose_create_incident",
            "propose_incident_update",
            "propose_delete_incident",
            "commit_incident_update",
            "rollback_incident_update",
            "add_incident_worknote",
        }
        if any(t in action_tools for t in tool_names):
            self.current_turn_route = "ACTION"
        elif "search_knowledge_base" in tool_names and self.current_turn_route != "ACTION":
            self.current_turn_route = "VECTOR"
        elif any(
            t in {"query_incidents_sql", "lookup_incident", "get_incident_stats", "get_recent_audits"}
            for t in tool_names
        ) and self.current_turn_route not in {"ACTION", "VECTOR"}:
            self.current_turn_route = "SQL"
        return self.current_turn_route

    def mark_user_input(self, pcm_bytes: Optional[bytes] = None) -> None:
        """Record timestamp of latest active user speech chunk before the model's first audio reply."""
        if self.turn_first_audio_emitted:
            return
        now = time.perf_counter()
        if pcm_bytes:
            try:
                if audioop.rms(pcm_bytes, 2) > 200 or self.last_user_activity_ts is None:
                    self.last_user_activity_ts = now
            except Exception:
                self.last_user_activity_ts = now
        else:
            self.last_user_activity_ts = now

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
        return max(1, round((time.perf_counter() - self.last_user_activity_ts) * 1000))

    def reset_turn(self) -> None:
        """Clear per-turn audio latency state on turn completion or barge-in interruption."""
        self.turn_first_audio_emitted = False
        self.last_user_activity_ts = None
        self.audio_chunks_in_turn = 0
        self.current_turn_route = "GENERAL"
        self.current_turn_source = "voice"


def _merge_transcript(parts: List[str]) -> str:
    """Join incremental transcription fragments into a clean sentence without double spaces."""
    joined = "".join(parts).strip()
    return " ".join(joined.split())


@router.websocket("/ws/voice")
async def voice_websocket(
    websocket: WebSocket,
    user_id: int = 1,
    user_name: str = "SRE Engineer",
    conversation_id: Optional[int] = None,
):
    """Bridge full-duplex 16kHz/24kHz PCM16 audio, DB-backed history, and Telemetry HUD JSON."""
    await websocket.accept()
    ws_send_lock = asyncio.Lock()
    gemini_send_lock = asyncio.Lock()
    state = VoiceTurnState()
    tool_executor = ITSMToolExecutor(actor=user_name)

    if conversation_id is None:
        conv = await asyncio.to_thread(conversation_interface.get_or_create_default_conversation, user_id)
        active_conv_id = int(conv["conversation_id"])
    else:
        active_conv_id = int(conversation_id)

    async def send_json(payload: Dict[str, Any]) -> None:
        async with ws_send_lock:
            await websocket.send_text(json.dumps(payload))

    async def send_bytes(data: bytes) -> None:
        async with ws_send_lock:
            await websocket.send_bytes(data)

    async def flush_voice_buffers(save_user: bool = True, save_assistant: bool = True) -> None:
        """Persist accumulated user/assistant transcripts to PostgreSQL with accurate route & source."""
        if save_user and state.user_buf:
            user_text = _merge_transcript(state.user_buf)
            state.user_buf.clear()
            if user_text:
                await asyncio.to_thread(
                    conversation_interface.save_message,
                    user_id,
                    "user",
                    user_text,
                    active_conv_id,
                    state.current_turn_source,
                    None,
                )
        if save_assistant and state.assistant_buf:
            assistant_text = _merge_transcript(state.assistant_buf)
            state.assistant_buf.clear()
            if assistant_text:
                await asyncio.to_thread(
                    conversation_interface.save_message,
                    user_id,
                    "assistant",
                    assistant_text,
                    active_conv_id,
                    state.current_turn_source,
                    state.current_turn_route,
                )

    await send_json(
        {
            "type": "session_status",
            "status": "connecting",
            "model": VOICE_MODEL,
            "region": VERTEX_LOCATION,
            "user_id": user_id,
            "conversation_id": active_conv_id,
        }
    )

    try:
        client = get_genai_client(VERTEX_LOCATION)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            temperature=0.45,
            max_output_tokens=600,
            system_instruction=types.Content(parts=[types.Part(text=VOICE_SYSTEM_INSTRUCTION)]),
            tools=get_voice_tool_declarations(),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                    prefix_padding_ms=300,
                    silence_duration_ms=1400,
                )
            ),
            speech_config=types.SpeechConfig(
                language_code="en-IN",
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede")
                ),
            ),
        )

        async with client.aio.live.connect(model=VOICE_MODEL, config=config) as session:
            logger.info(
                f"Gemini Live session established: model={VOICE_MODEL}, region={VERTEX_LOCATION}, "
                f"user={user_name}, conversation_id={active_conv_id}"
            )

            # Seed recent text/voice history from this conversation once before streaming starts
            prior_msgs = await asyncio.to_thread(
                conversation_interface.get_last_messages, user_id, 6, active_conv_id
            )
            if prior_msgs:
                context_turns = [
                    types.Content(
                        role="user" if m["role"] == "user" else "model",
                        parts=[types.Part(text=m["content"])],
                    )
                    for m in prior_msgs
                    if m.get("content")
                ]
                if context_turns:
                    async with gemini_send_lock:
                        await session.send_client_content(turns=context_turns, turn_complete=False)

            await send_json(
                {
                    "type": "session_status",
                    "status": "connected",
                    "model": VOICE_MODEL,
                    "region": VERTEX_LOCATION,
                    "conversation_id": active_conv_id,
                }
            )

            async def browser_to_gemini() -> None:
                """Forward 16kHz PCM audio and UI JSON commands from React to Gemini Live."""
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        break

                    if message.get("bytes") is not None:
                        pcm_bytes = message["bytes"]
                        if pcm_bytes:
                            state.mark_user_input(pcm_bytes)
                            async with gemini_send_lock:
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
                                state.current_turn_source = "text"
                                state.last_user_activity_ts = time.perf_counter()
                                await send_json(
                                    {
                                        "type": "transcript",
                                        "role": "user",
                                        "text": text,
                                        "finished": True,
                                        "source": "text",
                                    }
                                )
                                await asyncio.to_thread(
                                    conversation_interface.save_message,
                                    user_id,
                                    "user",
                                    text,
                                    active_conv_id,
                                    "text",
                                    None,
                                )
                                # Use realtime_input(text=...) so active audio VAD stays synchronized across turns
                                async with gemini_send_lock:
                                    await session.send_realtime_input(text=text)

                        elif msg_type == "audio_stream_end":
                            async with gemini_send_lock:
                                await session.send_realtime_input(audio_stream_end=True)

                        elif msg_type == "approve_proposal":
                            proposal_id = str(data.get("proposal_id", ""))
                            result, events = await asyncio.to_thread(tool_executor.commit_by_id, proposal_id)
                            for ev in events:
                                await send_json(ev)
                            async with gemini_send_lock:
                                await session.send_realtime_input(
                                    text=(
                                        f"[UI Action] Engineer clicked Approve for proposal {proposal_id}. "
                                        f"Result: {json.dumps(result)}. Briefly confirm this in one short sentence."
                                    )
                                )

                        elif msg_type == "reject_proposal":
                            proposal_id = str(data.get("proposal_id", ""))
                            _, events = await asyncio.to_thread(tool_executor.reject_by_id, proposal_id)
                            for ev in events:
                                await send_json(ev)
                            async with gemini_send_lock:
                                await session.send_realtime_input(
                                    text=f"[UI Action] Engineer rejected proposal {proposal_id}. Acknowledge briefly."
                                )

                        elif msg_type == "rollback_audit":
                            audit_id = int(data.get("audit_id"))
                            result, events = await asyncio.to_thread(
                                tool_executor.rollback_by_id, audit_id, "HUD Rollback button clicked"
                            )
                            for ev in events:
                                await send_json(ev)
                            async with gemini_send_lock:
                                await session.send_realtime_input(
                                    text=(
                                        f"[UI Action] Engineer rolled back audit #{audit_id}. "
                                        f"Result: {json.dumps(result)}. Confirm briefly."
                                    )
                                )

            async def gemini_to_browser() -> None:
                """Stream 24kHz PCM audio, transcripts, barge-ins, and tool results to React."""
                while True:
                    live_ws = getattr(session, "_ws", None)
                    if live_ws is not None and getattr(live_ws, "close_code", None) is not None:
                        logger.warning(f"Gemini Live upstream WS closed with code={live_ws.close_code}")
                        break

                    received_any = False
                    async for response in session.receive():
                        received_any = True
                        server_content = response.server_content
                        if server_content:
                            if server_content.interrupted:
                                state.barge_in_count += 1
                                await flush_voice_buffers(save_user=True, save_assistant=True)
                                state.reset_turn()
                                logger.info(f"Barge-in triggered (count={state.barge_in_count})")
                                await send_json({"type": "clear_audio"})
                                await send_json(
                                    {
                                        "type": "barge_in",
                                        "count": state.barge_in_count,
                                        "timestamp": time.time(),
                                    }
                                )

                            if server_content.input_transcription and server_content.input_transcription.text:
                                chunk = server_content.input_transcription.text
                                finished = bool(server_content.input_transcription.finished)
                                state.mark_user_input()
                                state.user_buf.append(chunk)
                                await send_json(
                                    {
                                        "type": "transcript",
                                        "role": "user",
                                        "text": chunk,
                                        "finished": finished,
                                        "source": "voice",
                                    }
                                )
                                if finished:
                                    await flush_voice_buffers(save_user=True, save_assistant=False)

                            if server_content.output_transcription and server_content.output_transcription.text:
                                # Flush any pending user voice turn before assistant output begins
                                if state.user_buf:
                                    await flush_voice_buffers(save_user=True, save_assistant=False)
                                chunk = server_content.output_transcription.text
                                finished = bool(server_content.output_transcription.finished)
                                state.assistant_buf.append(chunk)
                                await send_json(
                                    {
                                        "type": "transcript",
                                        "role": "assistant",
                                        "text": chunk,
                                        "finished": finished,
                                        "source": state.current_turn_source,
                                        "route": state.current_turn_route,
                                    }
                                )
                                if finished:
                                    await flush_voice_buffers(save_user=False, save_assistant=True)

                            if server_content.model_turn and server_content.model_turn.parts:
                                for part in server_content.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        state.audio_chunks_in_turn += 1
                                        latency_ms = state.pop_latency_ms()
                                        if latency_ms is not None:
                                            await send_json({"type": "telemetry", "latency_ms": latency_ms})
                                        await send_bytes(part.inline_data.data)

                            if server_content.turn_complete:
                                logger.info(
                                    f"Gemini Live turn_complete (audio_chunks={state.audio_chunks_in_turn}, route={state.current_turn_route})"
                                )
                                final_route = state.current_turn_route
                                final_source = state.current_turn_source
                                await flush_voice_buffers(save_user=True, save_assistant=True)
                                state.reset_turn()
                                await send_json({"type": "turn_complete", "route": final_route, "source": final_source})

                        tool_call = response.tool_call
                        if tool_call and tool_call.function_calls:
                            await flush_voice_buffers(save_user=True, save_assistant=False)
                            fn_names = [fc.name for fc in tool_call.function_calls]
                            turn_route = state.record_tool_route(fn_names)
                            logger.info(f"Gemini Live tool_call: {fn_names} (route={turn_route})")
                            await send_json({"type": "tool_status", "status": "running", "tools": fn_names, "route": turn_route})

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
                            async with gemini_send_lock:
                                await session.send_tool_response(function_responses=function_responses)

                    if not received_any:
                        break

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
        logger.error(f"Voice WebSocket error: {exc}", exc_info=True)
        try:
            await send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
    finally:
        await flush_voice_buffers(save_user=True, save_assistant=True)
        try:
            await websocket.close()
        except Exception:
            pass

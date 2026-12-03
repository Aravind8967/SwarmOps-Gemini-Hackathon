import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Bot,
  Check,
  FileText,
  History,
  Mic,
  MicOff,
  PhoneOff,
  Radio,
  RotateCcw,
  Send,
  Sparkles,
  Volume2,
  X,
  Zap,
} from 'lucide-react';
import { VoiceAudioEngine } from '../utils/voiceAudio';

export default function VoiceCopilotPanel({ user, onStatsRefresh, onSelectIncident }) {
  const [connState, setConnState] = useState('disconnected'); // disconnected | connecting | connected | error
  const [muted, setMuted] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [latencyMs, setLatencyMs] = useState(null);
  const [bargeInCount, setBargeInCount] = useState(0);
  const [bargeInFlash, setBargeInFlash] = useState(false);
  const [activeTools, setActiveTools] = useState([]);
  const [errorMsg, setErrorMsg] = useState(null);

  const [transcripts, setTranscripts] = useState([]);
  const [citations, setCitations] = useState([]);
  const [citationQuery, setCitationQuery] = useState('');
  const [pendingProposal, setPendingProposal] = useState(null);
  const [audits, setAudits] = useState([]);
  const [textCmd, setTextCmd] = useState('');

  const wsRef = useRef(null);
  const audioRef = useRef(null);
  const transcriptEndRef = useRef(null);

  useEffect(() => {
    fetchAudits();
    return () => {
      disconnectVoice();
    };
  }, []);

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [transcripts]);

  const fetchAudits = async () => {
    try {
      const res = await fetch('/api/audit?limit=15');
      if (res.ok) {
        const data = await res.json();
        setAudits(data.audits || []);
      }
    } catch (err) {
      console.error('Failed to fetch audits:', err);
    }
  };

  const appendTranscriptChunk = (role, text, finished) => {
    if (!text) return;
    setTranscripts((prev) => {
      const next = [...prev];
      const last = next[next.length - 1];
      if (last && last.role === role && !last.finished) {
        next[next.length - 1] = {
          ...last,
          text: `${last.text}${text}`,
          finished: Boolean(finished),
        };
      } else {
        next.push({
          id: `${Date.now()}-${Math.random()}`,
          role,
          text,
          finished: Boolean(finished),
        });
      }
      return next;
    });
  };

  const connectVoice = async () => {
    if (connState === 'connected' || connState === 'connecting') return;
    setErrorMsg(null);
    setConnState('connecting');

    const engine = new VoiceAudioEngine();
    audioRef.current = engine;

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const userName = encodeURIComponent(user?.user_name || 'SRE Engineer');
    const userId = encodeURIComponent(user?.user_id || 1);
    const wsUrl = `${proto}//${window.location.host}/ws/voice?user_id=${userId}&user_name=${userName}`;

    const ws = new WebSocket(wsUrl);
    ws.binaryType = 'arraybuffer';
    wsRef.current = ws;

    ws.onopen = async () => {
      try {
        await engine.startMic(
          (pcmBuffer) => {
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(pcmBuffer);
            }
          },
          (level) => setMicLevel(level)
        );
      } catch (micErr) {
        setErrorMsg(`Microphone error: ${micErr.message}. You can still send text commands below.`);
      }
    };

    ws.onmessage = (event) => {
      if (event.data instanceof ArrayBuffer) {
        engine.playPcm24k(event.data);
        return;
      }

      try {
        const msg = JSON.parse(event.data);
        switch (msg.type) {
          case 'session_status':
            if (msg.status === 'connected') {
              setConnState('connected');
            }
            break;
          case 'clear_audio':
            engine.clearAudio();
            break;
          case 'barge_in':
            setBargeInCount(msg.count || 1);
            setBargeInFlash(true);
            setTimeout(() => setBargeInFlash(false), 1200);
            break;
          case 'latency_ms':
            setLatencyMs(msg.ms);
            break;
          case 'transcript':
            appendTranscriptChunk(msg.role, msg.text, msg.finished);
            break;
          case 'turn_complete':
            setTranscripts((prev) =>
              prev.map((t, i) => (i === prev.length - 1 ? { ...t, finished: true } : t))
            );
            break;
          case 'tool_status':
            setActiveTools(msg.status === 'running' ? msg.tools || [] : []);
            break;
          case 'citations':
            setCitationQuery(msg.query || '');
            setCitations(msg.items || []);
            break;
          case 'proposal_diff':
            setPendingProposal(msg.proposal || null);
            break;
          case 'proposal_resolved':
            setPendingProposal((cur) =>
              cur && cur.proposal_id === msg.proposal_id ? null : cur
            );
            break;
          case 'audit':
            if (msg.entry) {
              setAudits((prev) => {
                const updated = prev.map((a) =>
                  msg.rolled_back_audit_id && a.audit_id === msg.rolled_back_audit_id
                    ? { ...a, rolled_back: true }
                    : a
                );
                return [msg.entry, ...updated].slice(0, 20);
              });
            }
            break;
          case 'stats_refresh':
            onStatsRefresh?.();
            break;
          case 'error':
            setErrorMsg(msg.message || 'Voice session error');
            setConnState('error');
            break;
          default:
            break;
        }
      } catch (err) {
        console.error('WS JSON parse error:', err);
      }
    };

    ws.onerror = () => {
      setErrorMsg('WebSocket connection error. Verify FastAPI backend is running on port 8000.');
      setConnState('error');
    };

    ws.onclose = () => {
      engine.dispose();
      audioRef.current = null;
      wsRef.current = null;
      setMicLevel(0);
      setActiveTools([]);
      setConnState('disconnected');
    };
  };

  const disconnectVoice = () => {
    if (wsRef.current) {
      try {
        wsRef.current.close();
      } catch {}
      wsRef.current = null;
    }
    if (audioRef.current) {
      audioRef.current.dispose();
      audioRef.current = null;
    }
    setConnState('disconnected');
    setMicLevel(0);
  };

  const toggleMute = () => {
    const next = !muted;
    setMuted(next);
    audioRef.current?.setMuted(next);
  };

  const sendWsJson = (payload) => {
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(payload));
      return true;
    }
    return false;
  };

  const handleSendText = (e) => {
    e.preventDefault();
    const trimmed = textCmd.trim();
    if (!trimmed) return;
    if (sendWsJson({ type: 'text_input', text: trimmed })) {
      setTextCmd('');
    }
  };

  const handleApproveProposal = async (proposalId) => {
    if (sendWsJson({ type: 'approve_proposal', proposal_id: proposalId })) return;
    const res = await fetch(`/api/proposals/${proposalId}/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actor: user?.user_name || 'SRE Engineer' }),
    });
    if (res.ok) {
      setPendingProposal(null);
      fetchAudits();
      onStatsRefresh?.();
    }
  };

  const handleRejectProposal = (proposalId) => {
    if (!sendWsJson({ type: 'reject_proposal', proposal_id: proposalId })) {
      setPendingProposal(null);
    }
  };

  const handleRollback = async (auditId) => {
    if (sendWsJson({ type: 'rollback_audit', audit_id: auditId })) return;
    const res = await fetch(`/api/audit/${auditId}/rollback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        actor: user?.user_name || 'SRE Engineer',
        reason: 'HUD Rollback button clicked',
      }),
    });
    if (res.ok) {
      fetchAudits();
      onStatsRefresh?.();
    }
  };

  const voiceQuickPrompts = [
    'How many open critical incidents do we have right now?',
    'Have we seen Kubernetes CrashLoopBackOff or Redis OOM before?',
    'Look up INC20260465 and propose closing it with pool timeout fix',
  ];

  const latencyClass =
    latencyMs == null ? '' : latencyMs < 700 ? 'good' : latencyMs < 1300 ? 'warn' : 'slow';

  return (
    <div className="voice-hud-root">
      {/* Telemetry Status Strip */}
      <div className="telemetry-bar">
        <div className="telemetry-pills">
          <span className={`hud-pill ${connState === 'connected' ? 'live' : ''}`}>
            <Radio size={13} />
            {connState === 'connected'
              ? 'LIVE · gemini-3.8-live (asia-south1)'
              : connState === 'connecting'
              ? 'Connecting to asia-south1...'
              : 'Voice Offline'}
          </span>

          <span className={`hud-pill ${latencyClass}`}>
            <Zap size={13} />
            First-Audio: {latencyMs != null ? `${latencyMs} ms` : '--'}
          </span>

          <span className={`hud-pill ${bargeInFlash ? 'barge-flash' : ''}`}>
            <Volume2 size={13} />
            Barge-Ins: {bargeInCount}
          </span>

          {activeTools.length > 0 && (
            <span className="hud-pill tool-running">
              <Activity size={13} className="spin" />
              Tool: {activeTools.join(', ')}
            </span>
          )}
        </div>

        <div className="voice-controls">
          {connState === 'connected' && (
            <>
              <div className="mic-meter" title="16kHz PCM16 Mic Level">
                <div className="mic-meter-fill" style={{ width: `${Math.round(micLevel * 100)}%` }} />
              </div>
              <button
                className={`btn-voice-sec ${muted ? 'muted' : ''}`}
                onClick={toggleMute}
                title={muted ? 'Unmute Mic' : 'Mute Mic'}
              >
                {muted ? <MicOff size={15} /> : <Mic size={15} />}
                <span>{muted ? 'Muted' : 'Mic On'}</span>
              </button>
              <button className="btn-voice-stop" onClick={disconnectVoice}>
                <PhoneOff size={15} />
                <span>End Voice</span>
              </button>
            </>
          )}
          {connState !== 'connected' && (
            <button
              className="btn-voice-start"
              onClick={connectVoice}
              disabled={connState === 'connecting'}
            >
              <Mic size={15} />
              <span>{connState === 'connecting' ? 'Connecting...' : 'Start Voice Session'}</span>
            </button>
          )}
        </div>
      </div>

      {errorMsg && <div className="error-banner" style={{ margin: '8px 16px 0' }}>{errorMsg}</div>}

      {/* Main Split Workspace: Left Transcript | Right Telemetry HUD */}
      <div className="voice-split-grid">
        {/* Left: Live Voice Transcript */}
        <div className="voice-transcript-pane">
          <div className="pane-title">
            <Sparkles size={14} />
            <span>Live Conversation Transcript (16kHz In / 24kHz Out)</span>
          </div>

          <div className="voice-transcript-scroll">
            {transcripts.length === 0 ? (
              <div className="voice-empty-state">
                <Bot size={28} color="#818cf8" />
                <p>
                  Click <strong>Start Voice Session</strong> and speak naturally—or interrupt Gemini
                  mid-sentence to test <code>&lt;20ms</code> barge-in audio flushing.
                </p>
                <div className="quick-chip-col">
                  {voiceQuickPrompts.map((p, idx) => (
                    <button
                      key={idx}
                      className="suggestion-chip"
                      disabled={connState !== 'connected'}
                      onClick={() => sendWsJson({ type: 'text_input', text: p })}
                    >
                      {p}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              transcripts.map((t) => (
                <div key={t.id} className={`message-item ${t.role}`}>
                  <div className="msg-avatar">{t.role === 'user' ? 'U' : <Bot size={16} />}</div>
                  <div className="msg-bubble">
                    <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginBottom: '2px' }}>
                      {t.role === 'user' ? 'Engineer (Voice)' : 'Gemini 3.8 Live'}
                    </div>
                    <div>{t.text}</div>
                  </div>
                </div>
              ))
            )}
            <div ref={transcriptEndRef} />
          </div>

          <form className="voice-text-fallback" onSubmit={handleSendText}>
            <input
              type="text"
              className="chat-input"
              placeholder={
                connState === 'connected'
                  ? 'Speak into mic or type a quick prompt into the Live session...'
                  : 'Start Voice Session first to stream audio or send live prompts...'
              }
              value={textCmd}
              onChange={(e) => setTextCmd(e.target.value)}
              disabled={connState !== 'connected'}
            />
            <button
              type="submit"
              className="btn-send"
              disabled={connState !== 'connected' || !textCmd.trim()}
            >
              <Send size={15} />
            </button>
          </form>
        </div>

        {/* Right: Telemetry HUD (Proposal Diff, Citations, Audit & Rollback) */}
        <div className="voice-telemetry-pane">
          {/* 1. Pending Proposal Diff */}
          {pendingProposal && (
            <div className="hud-card proposal-card">
              <div className="hud-card-header">
                <div className="hud-card-title">
                  <AlertTriangle size={15} color="#fbbf24" />
                  <span>Proposed Ticket Update ({pendingProposal.incident_id})</span>
                </div>
                <span className="badge-pending">Awaiting Approval</span>
              </div>
              <div className="proposal-reason">{pendingProposal.reason}</div>
              <div className="diff-table">
                {Object.keys(pendingProposal.after || {}).map((field) => (
                  <div key={field} className="diff-row">
                    <div className="diff-field">{field}</div>
                    <div className="diff-before">{String(pendingProposal.before?.[field] ?? '—')}</div>
                    <div className="diff-arrow">→</div>
                    <div className="diff-after">{String(pendingProposal.after?.[field])}</div>
                  </div>
                ))}
              </div>
              <div className="proposal-actions">
                <button
                  className="btn-approve"
                  onClick={() => handleApproveProposal(pendingProposal.proposal_id)}
                >
                  <Check size={14} />
                  <span>Approve & Commit</span>
                </button>
                <button
                  className="btn-reject"
                  onClick={() => handleRejectProposal(pendingProposal.proposal_id)}
                >
                  <X size={14} />
                  <span>Reject</span>
                </button>
              </div>
            </div>
          )}

          {/* 2. Grounded RAG Citations */}
          <div className="hud-card">
            <div className="hud-card-header">
              <div className="hud-card-title">
                <FileText size={15} color="#818cf8" />
                <span>Grounded Citations (gemini-embedding-001 · 768d)</span>
              </div>
              {citationQuery && <span className="hud-sub">{citations.length} hits</span>}
            </div>
            {citations.length === 0 ? (
              <div className="hud-empty">
                Ask about an error, SOP, or past outage to see grounded pgvector citations here.
              </div>
            ) : (
              <div className="citation-list">
                {citations.map((c, idx) => (
                  <div key={`${c.source_id}-${idx}`} className="citation-item">
                    <div className="citation-top">
                      <span className={`source-tag ${c.source_type === 'SOP' ? 'sop' : 'inc'}`}>
                        {c.source_type}
                      </span>
                      {c.source_type === 'INCIDENT' ? (
                        <button
                          className="citation-link"
                          onClick={() => onSelectIncident?.(c.source_id)}
                        >
                          {c.source_id}
                        </button>
                      ) : (
                        <strong style={{ fontSize: '0.8rem', color: '#c4b5fd' }}>{c.source_id}</strong>
                      )}
                      <span className="sim-badge">{Math.round((c.similarity || 0) * 100)}% match</span>
                    </div>
                    <div className="citation-title">{c.title}</div>
                    <div className="citation-snippet">{c.snippet}</div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 3. Immutable Audit & Rollback Log */}
          <div className="hud-card">
            <div className="hud-card-header">
              <div className="hud-card-title">
                <History size={15} color="#34d399" />
                <span>Audit & Rollback Trail (incident.incident_audit)</span>
              </div>
              <span className="hud-sub">{audits.length} recent</span>
            </div>
            {audits.length === 0 ? (
              <div className="hud-empty">
                No mutations committed yet. Voice-approved updates appear here with instant rollback.
              </div>
            ) : (
              <div className="audit-list">
                {audits.map((a) => (
                  <div key={a.audit_id} className="audit-item">
                    <div className="audit-top">
                      <span className={`audit-action ${a.action === 'ROLLBACK' ? 'rb' : 'upd'}`}>
                        #{a.audit_id} {a.action}
                      </span>
                      <button
                        className="citation-link"
                        onClick={() => onSelectIncident?.(a.incident_id)}
                      >
                        {a.incident_id}
                      </button>
                      <span className="audit-actor">by {a.actor}</span>
                      {a.action === 'UPDATE' && !a.rolled_back && (
                        <button
                          className="btn-rollback"
                          onClick={() => handleRollback(a.audit_id)}
                          title="Revert incident to before_data JSON"
                        >
                          <RotateCcw size={12} />
                          <span>Rollback</span>
                        </button>
                      )}
                      {a.rolled_back && <span className="rolled-back-tag">Rolled Back</span>}
                    </div>
                    <div className="audit-reason">{a.reason}</div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

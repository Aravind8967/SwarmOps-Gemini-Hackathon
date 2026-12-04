import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Bot,
  Check,
  Edit3,
  FileText,
  History,
  MessageSquare,
  Mic,
  MicOff,
  PhoneOff,
  Plus,
  Radio,
  RotateCcw,
  Send,
  Sparkles,
  Trash2,
  Volume2,
  X,
  Zap,
} from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import { VoiceAudioEngine } from '../utils/voiceAudio';

export default function AIChatInterface({ user, promptInject, onStatsRefresh, onSelectIncident }) {
  // Conversations state
  const [conversations, setConversations] = useState([]);
  const [activeConvId, setActiveConvId] = useState(null);
  const [editingConvId, setEditingConvId] = useState(null);
  const [editingTitle, setEditingTitle] = useState('');

  // Unified messages & text input state
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);

  // Voice & Telemetry HUD state
  const [connState, setConnState] = useState('disconnected'); // disconnected | connecting | connected | error
  const [muted, setMuted] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [latencyMs, setLatencyMs] = useState(null);
  const [bargeInCount, setBargeInCount] = useState(0);
  const [bargeInFlash, setBargeInFlash] = useState(false);
  const [activeTools, setActiveTools] = useState([]);
  const [errorMsg, setErrorMsg] = useState(null);

  const [citations, setCitations] = useState([]);
  const [citationQuery, setCitationQuery] = useState('');
  const [pendingProposal, setPendingProposal] = useState(null);
  const [audits, setAudits] = useState([]);

  const wsRef = useRef(null);
  const audioRef = useRef(null);
  const messagesEndRef = useRef(null);
  const lastBargeTsRef = useRef(0);

  useEffect(() => {
    if (user?.user_id) {
      loadConversations();
      fetchAudits();
    }
    return () => {
      disconnectVoice();
    };
  }, [user?.user_id]);

  useEffect(() => {
    if (activeConvId) {
      fetchConversationMessages(activeConvId);
    }
  }, [activeConvId]);

  useEffect(() => {
    if (promptInject?.text) {
      sendUnifiedMessage(promptInject.text);
    }
  }, [promptInject]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, loading]);

  // Global Alt + M keyboard shortcut to start voice session or toggle mic mute
  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.altKey && e.key.toLowerCase() === 'm') {
        e.preventDefault();
        if (connState === 'connected') {
          toggleMute();
        } else if (connState !== 'connecting') {
          connectVoice();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [connState, muted, activeConvId, user?.user_id]);

  const loadConversations = async () => {
    try {
      const res = await fetch(`/api/conversations/${user.user_id}`);
      if (!res.ok) return;
      const data = await res.json();
      const list = data.conversations || [];
      setConversations(list);
      if (list.length > 0 && !activeConvId) {
        setActiveConvId(list[0].conversation_id);
      }
    } catch (err) {
      console.error('Failed to load conversations:', err);
    }
  };

  const handleCreateConversation = async () => {
    disconnectVoice();
    try {
      const title = `Incident Session #${conversations.length + 1}`;
      const res = await fetch('/api/conversations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: user.user_id, title }),
      });
      if (!res.ok) return;
      const data = await res.json();
      if (data.conversation) {
        setConversations((prev) => [data.conversation, ...prev]);
        setActiveConvId(data.conversation.conversation_id);
        setCitations([]);
        setCitationQuery('');
        setPendingProposal(null);
        setLatencyMs(null);
        setBargeInCount(0);
      }
    } catch (err) {
      console.error('Failed to create conversation:', err);
    }
  };

  const handleSelectConversation = (convId) => {
    if (convId === activeConvId) return;
    disconnectVoice();
    setActiveConvId(convId);
    setErrorMsg(null);
  };

  const startRename = (conv, e) => {
    e.stopPropagation();
    setEditingConvId(conv.conversation_id);
    setEditingTitle(conv.title);
  };

  const saveRename = async (convId) => {
    const trimmed = editingTitle.trim();
    setEditingConvId(null);
    if (!trimmed) return;
    try {
      const res = await fetch(`/api/conversations/${convId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: trimmed }),
      });
      if (res.ok) {
        const data = await res.json();
        setConversations((prev) =>
          prev.map((c) => (c.conversation_id === convId ? { ...c, title: data.conversation.title } : c))
        );
      }
    } catch (err) {
      console.error('Rename failed:', err);
    }
  };

  const handleDeleteConversation = async (convId, e) => {
    e.stopPropagation();
    if (!window.confirm('Delete this conversation and its saved messages?')) return;
    if (convId === activeConvId) disconnectVoice();
    try {
      const res = await fetch(`/api/conversations/${convId}`, { method: 'DELETE' });
      if (res.ok) {
        const remaining = conversations.filter((c) => c.conversation_id !== convId);
        if (remaining.length === 0) {
          setConversations([]);
          setActiveConvId(null);
          await loadConversations();
        } else {
          setConversations(remaining);
          if (activeConvId === convId) {
            setActiveConvId(remaining[0].conversation_id);
          }
        }
      }
    } catch (err) {
      console.error('Delete conversation failed:', err);
    }
  };

  const fetchConversationMessages = async (convId) => {
    try {
      const res = await fetch(`/api/conversations/${convId}/messages?limit=100`);
      if (!res.ok) return;
      const data = await res.json();
      if (data.messages && data.messages.length > 0) {
        setMessages(data.messages.map((m) => ({ ...m, finished: true })));
      } else {
        setMessages([
          {
            role: 'assistant',
            source: 'text',
            route: 'GENERAL',
            finished: true,
            content: `Hello ${user.user_name || 'Engineer'}! Ask anything below or press **Alt + M** to speak directly with **Gemini 3.8 Live** (asia-south1). Both voice and text turns save to this conversation.`,
          },
        ]);
      }
    } catch (err) {
      console.error('Error fetching conversation messages:', err);
    }
  };

  const handleClearHistory = async () => {
    if (!activeConvId) return;
    if (!window.confirm('Clear all messages in this conversation?')) return;
    try {
      const res = await fetch(`/api/history/${user.user_id}?conversation_id=${activeConvId}`, {
        method: 'DELETE',
      });
      if (res.ok) {
        setMessages([
          {
            role: 'assistant',
            source: 'text',
            route: 'GENERAL',
            finished: true,
            content: 'Conversation cleared. Type a question or press **Alt + M** to speak.',
          },
        ]);
        setCitations([]);
        setCitationQuery('');
        setPendingProposal(null);
        setLatencyMs(null);
        setBargeInCount(0);
      }
    } catch (err) {
      console.error('Error clearing history:', err);
    }
  };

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

  const appendTranscriptChunk = (role, text, finished, source = 'voice', route = null) => {
    if (!text) return;
    setMessages((prev) => {
      const next = [...prev];
      const last = next[next.length - 1];
      const resolvedRoute = route || (role === 'assistant' ? 'GENERAL' : null);
      if (last && last.role === role && last.source === source && !last.finished) {
        next[next.length - 1] = {
          ...last,
          content: `${last.content}${text}`,
          route: route || last.route,
          finished: Boolean(finished),
        };
      } else {
        next.push({
          id: `${Date.now()}-${Math.random()}`,
          role,
          source,
          route: resolvedRoute,
          content: text,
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
    setMuted(false);

    const engine = new VoiceAudioEngine();
    // Unlock 24kHz playback AudioContext synchronously inside user click / Alt+M gesture
    engine.unlockPlayback();
    audioRef.current = engine;

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const userName = encodeURIComponent(user?.user_name || 'SRE Engineer');
    const userId = encodeURIComponent(user?.user_id || 1);
    const convParam = activeConvId ? `&conversation_id=${encodeURIComponent(activeConvId)}` : '';
    const wsUrl = `${proto}//${window.location.host}/ws/voice?user_id=${userId}&user_name=${userName}${convParam}`;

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
        setErrorMsg(`Microphone error: ${micErr.message}. You can still type prompts below.`);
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
          case 'clear_audio': {
            engine.clearAudio();
            const now = Date.now();
            if (now - lastBargeTsRef.current > 150) {
              lastBargeTsRef.current = now;
              setBargeInCount((c) => c + 1);
              setBargeInFlash(true);
              setTimeout(() => setBargeInFlash(false), 1200);
            }
            break;
          }
          case 'barge_in': {
            const now = Date.now();
            if (now - lastBargeTsRef.current > 150) {
              lastBargeTsRef.current = now;
              setBargeInCount((c) => c + 1);
              setBargeInFlash(true);
              setTimeout(() => setBargeInFlash(false), 1200);
            }
            break;
          }
          case 'telemetry':
          case 'latency_ms':
            if (msg.latency_ms != null || msg.ms != null) {
              setLatencyMs(msg.latency_ms ?? msg.ms);
            }
            break;
          case 'transcript':
            appendTranscriptChunk(msg.role, msg.text, msg.finished, msg.source || 'voice', msg.route || null);
            break;
          case 'turn_complete':
            setMessages((prev) =>
              prev.map((m, i) =>
                i === prev.length - 1
                  ? { ...m, finished: true, route: m.role === 'assistant' ? (msg.route || m.route) : m.route }
                  : m
              )
            );
            loadConversations();
            break;
          case 'tool_status':
            setActiveTools(msg.status === 'running' ? msg.tools || [] : []);
            if (msg.route) {
              setMessages((prev) => {
                const idx = prev.length - 1;
                if (idx >= 0 && prev[idx].role === 'assistant' && !prev[idx].finished) {
                  return prev.map((m, i) => (i === idx ? { ...m, route: msg.route } : m));
                }
                return prev;
              });
            }
            break;
          case 'citations':
            if (Array.isArray(msg.items) && msg.items.length > 0) {
              setCitationQuery(msg.query || '');
              setCitations(msg.items.slice(0, 3));
            }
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
      setErrorMsg('WebSocket connection error. Verify FastAPI backend is running on port 3000.');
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
    setMuted(false);
    setMicLevel(0);
  };

  const toggleMute = () => {
    audioRef.current?.unlockPlayback();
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

  const sendUnifiedMessage = async (textOverride) => {
    const questionText = (textOverride ?? input).trim();
    if (!questionText || loading) return;
    if (!textOverride) setInput('');
    setErrorMsg(null);

    // If Live Voice session is connected, stream text into the live session so Gemini speaks + saves to DB
    if (connState === 'connected' && wsRef.current?.readyState === WebSocket.OPEN) {
      audioRef.current?.unlockPlayback();
      sendWsJson({ type: 'text_input', text: questionText });
      return;
    }

    // Otherwise use /api/chat (Gemini 3.5 Flash) and save to the same conversation_id
    setMessages((prev) => [
      ...prev,
      { role: 'user', source: 'text', content: questionText, finished: true },
    ]);
    setLoading(true);

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: user.user_id,
          question: questionText,
          conversation_id: activeConvId,
        }),
      });
      if (!res.ok) throw new Error('Failed to reach SwarmOps Vertex AI backend');

      const data = await res.json();
      if (data.telemetry?.latency_ms != null || data.latency_ms != null) {
        setLatencyMs(data.telemetry?.latency_ms ?? data.latency_ms);
      }
      if (Array.isArray(data.citations) && data.citations.length > 0) {
        setCitationQuery(questionText);
        setCitations(data.citations.slice(0, 3));
      }
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          source: 'text',
          route: data.route,
          content: data.answer,
          finished: true,
        },
      ]);
      loadConversations();
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          source: 'text',
          route: 'INVALID',
          content: `⚠️ Error: ${err.message}`,
          finished: true,
        },
      ]);
    } finally {
      setLoading(false);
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

  const presetPrompts = [
    'How many open critical incidents do we have?',
    'Have we seen Kubernetes CrashLoopBackOff or Redis OOM before?',
    'Look up INC20260465 and propose closing it with pool timeout fix',
  ];

  const latencyClass =
    latencyMs == null ? '' : latencyMs < 700 ? 'good' : latencyMs < 1300 ? 'warn' : 'slow';

  const activeConv = conversations.find((c) => c.conversation_id === activeConvId);

  return (
    <div className="ai-interface-container">
      {/* Unified Header + Telemetry Strip */}
      <div className="ai-header">
        <div className="ai-header-left">
          <div className="ai-avatar">
            {connState === 'connected' ? <Mic size={20} /> : <Bot size={20} />}
          </div>
          <div>
            <div className="ai-title">
              SwarmOps Unified Copilot
              {activeConv ? ` · ${activeConv.title}` : ''}
            </div>
            <div className="ai-subtitle">
              Single DB History · Voice (gemini-3.8-live) + Text (gemini-3.5-flash) · asia-south1
            </div>
          </div>
        </div>

        <div className="telemetry-pills">
          <span className={`hud-pill ${connState === 'connected' ? 'live' : ''}`}>
            <Radio size={12} />
            {connState === 'connected'
              ? 'VOICE LIVE'
              : connState === 'connecting'
              ? 'Connecting...'
              : 'Text Mode'}
          </span>

          <span className={`hud-pill ${latencyClass}`}>
            <Zap size={12} />
            {latencyMs != null ? `${latencyMs} ms` : '-- ms'}
          </span>

          <span className={`hud-pill ${bargeInFlash ? 'barge-flash' : ''}`}>
            <Volume2 size={12} />
            Barge-In: {bargeInCount}
          </span>

          {activeTools.length > 0 && (
            <span className="hud-pill tool-running">
              <Activity size={12} className="spin" />
              {activeTools.join(', ')}
            </span>
          )}

          <button
            className="btn-clear-chat"
            onClick={handleClearHistory}
            title="Clear messages in active conversation"
          >
            <Trash2 size={13} />
            <span>Clear</span>
          </button>
        </div>
      </div>

      {errorMsg && <div className="error-banner" style={{ margin: '8px 16px 0' }}>{errorMsg}</div>}

      {/* 3-Column Unified Workspace: Conversations | Unified Chat+Voice | Telemetry HUD */}
      <div className="unified-workspace-grid">
        {/* Column 1: Conversations Sidebar */}
        <aside className="conv-sidebar" data-tour="conversations-sidebar">
          <button className="btn-new-conv" onClick={handleCreateConversation}>
            <Plus size={15} />
            <span>New Chat</span>
          </button>

          <div className="conv-list">
            {conversations.map((conv) => {
              const isActive = conv.conversation_id === activeConvId;
              const isEditing = editingConvId === conv.conversation_id;

              return (
                <div
                  key={conv.conversation_id}
                  className={`conv-item ${isActive ? 'active' : ''}`}
                  onClick={() => handleSelectConversation(conv.conversation_id)}
                >
                  {isEditing ? (
                    <div
                      className="conv-rename-row"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <input
                        type="text"
                        className="conv-rename-input"
                        value={editingTitle}
                        autoFocus
                        onChange={(e) => setEditingTitle(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') saveRename(conv.conversation_id);
                          if (e.key === 'Escape') setEditingConvId(null);
                        }}
                      />
                      <button
                        className="conv-icon-btn"
                        onClick={() => saveRename(conv.conversation_id)}
                        title="Save name"
                      >
                        <Check size={13} />
                      </button>
                    </div>
                  ) : (
                    <>
                      <MessageSquare size={14} className="conv-item-icon" />
                      <div className="conv-item-text">
                        <div className="conv-item-title">{conv.title}</div>
                        <div className="conv-item-meta">{conv.message_count ?? 0} msgs</div>
                      </div>
                      <div className="conv-item-actions">
                        <button
                          className="conv-icon-btn"
                          onClick={(e) => startRename(conv, e)}
                          title="Rename conversation"
                        >
                          <Edit3 size={12} />
                        </button>
                        <button
                          className="conv-icon-btn danger"
                          onClick={(e) => handleDeleteConversation(conv.conversation_id, e)}
                          title="Delete conversation"
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    </>
                  )}
                </div>
              );
            })}
          </div>
        </aside>

        {/* Column 2: Unified Chat + Voice Timeline */}
        <section className="unified-chat-pane" data-tour="unified-chat">
          <div className="chat-messages">
            {messages.map((msg, index) => (
              <div key={msg.message_id || msg.id || index} className={`message-item ${msg.role}`}>
                <div className="msg-avatar">
                  {msg.role === 'user' ? 'U' : <Bot size={18} />}
                </div>
                <div className="msg-bubble">
                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '4px' }}>
                    {msg.source === 'voice' && (
                      <span className="route-badge VOICE">
                        <Mic size={10} style={{ marginRight: '3px' }} />
                        VOICE
                      </span>
                    )}
                    {msg.role === 'assistant' && msg.route && msg.route !== 'VOICE' && (
                      <span className={`route-badge ${msg.route}`}>
                        <Sparkles size={10} style={{ marginRight: '4px' }} />
                        {msg.route} ROUTE
                      </span>
                    )}
                  </div>
                  <div style={{ wordBreak: 'break-word' }}>
                    <ReactMarkdown>{msg.content}</ReactMarkdown>
                  </div>
                </div>
              </div>
            ))}

            {loading && (
              <div className="message-item assistant">
                <div className="msg-avatar">
                  <Bot size={18} />
                </div>
                <div className="msg-bubble" style={{ color: '#9ca3af', fontStyle: 'italic' }}>
                  Querying PostgreSQL & Vertex AI (asia-south1)...
                </div>
              </div>
            )}
            <div ref={messagesEndRef} />
          </div>

          {/* Preset Quick Prompts */}
          <div className="suggestions-bar">
            {presetPrompts.map((prompt, i) => (
              <button key={i} className="suggestion-chip" onClick={() => sendUnifiedMessage(prompt)}>
                <MessageSquare size={11} style={{ display: 'inline', marginRight: '5px' }} />
                {prompt}
              </button>
            ))}
          </div>

          {/* Unified Input Bar + Mic (Alt+M) */}
          <form
            className="chat-input-area"
            onSubmit={(e) => {
              e.preventDefault();
              sendUnifiedMessage();
            }}
          >
            {connState === 'connected' && (
              <div className="mic-meter" title="16kHz PCM16 Mic Level">
                <div className="mic-meter-fill" style={{ width: `${Math.round(micLevel * 100)}%` }} />
              </div>
            )}

            <button
              type="button"
              data-tour="mic-control"
              className={`btn-mic-unified ${
                connState === 'connected' ? (muted ? 'muted' : 'live') : ''
              }`}
              onClick={() => {
                if (connState === 'connected') {
                  toggleMute();
                } else if (connState !== 'connecting') {
                  connectVoice();
                }
              }}
              disabled={connState === 'connecting'}
              title="Start / Mute Voice Mic (Shortcut: Alt + M)"
            >
              {connState === 'connected' && muted ? <MicOff size={16} /> : <Mic size={16} />}
              <span>
                {connState === 'connecting'
                  ? 'Connecting...'
                  : connState === 'connected'
                  ? muted
                    ? 'Muted'
                    : 'Listening'
                  : 'Voice'}
              </span>
              <kbd className="kbd-hint">Alt+M</kbd>
            </button>

            {connState === 'connected' && (
              <button
                type="button"
                className="btn-voice-stop"
                onClick={disconnectVoice}
                title="Disconnect Voice Session"
              >
                <PhoneOff size={15} />
              </button>
            )}

            <input
              type="text"
              className="chat-input"
              placeholder={
                connState === 'connected'
                  ? 'Speak anytime or type here for Gemini 3.8 Live...'
                  : 'Ask about incidents, SOPs, or press Alt+M for live voice...'
              }
              value={input}
              onChange={(e) => setInput(e.target.value)}
            />

            <button type="submit" className="btn-send" disabled={loading || !input.trim()}>
              <span>Send</span>
              <Send size={15} />
            </button>
          </form>
        </section>

        {/* Column 3: Telemetry HUD (Proposal Diff, Grounded Citations, Audit & Rollback) */}
        <aside className="voice-telemetry-pane" data-tour="telemetry-hud">
          {pendingProposal && (
            <div className="hud-card proposal-card">
              <div className="hud-card-header">
                <div className="hud-card-title">
                  <AlertTriangle size={15} color="#fbbf24" />
                  <span>
                    {pendingProposal.proposal_type === 'CREATE'
                      ? 'Proposed New Incident'
                      : pendingProposal.proposal_type === 'DELETE'
                      ? `Proposed Delete (${pendingProposal.incident_id})`
                      : `Proposed Update (${pendingProposal.incident_id})`}
                  </span>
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

          <div className="hud-card">
            <div className="hud-card-header">
              <div className="hud-card-title">
                <FileText size={15} color="#818cf8" />
                <span>Grounded Citations (768d pgvector)</span>
              </div>
              {citationQuery && <span className="hud-sub">{citations.length} hits</span>}
            </div>
            {citations.length === 0 ? (
              <div className="hud-empty">
                Voice tool lookups & SOP matches appear here with similarity scores.
              </div>
            ) : (
              <div className="citation-list">
                {citations.slice(0, 3).map((c, idx) => {
                  const cid = c.id || c.source_id;
                  const simPct =
                    c.similarity_score != null
                      ? Math.round(c.similarity_score)
                      : Math.round((c.similarity || 0) * 100);
                  return (
                    <div key={`${cid}-${idx}`} className="citation-item">
                      <div className="citation-top">
                        <span className={`source-tag ${c.source_type === 'SOP' ? 'sop' : 'inc'}`}>
                          {c.source_type}
                        </span>
                        {c.source_type === 'INCIDENT' ? (
                          <button
                            className="citation-link"
                            onClick={() => onSelectIncident?.(cid)}
                          >
                            {cid}
                          </button>
                        ) : (
                          <strong style={{ fontSize: '0.78rem', color: '#c4b5fd' }}>{cid}</strong>
                        )}
                        <span className="sim-badge">{simPct}% match</span>
                      </div>
                      <div className="citation-title">{c.title}</div>
                      <div className="citation-snippet">{c.snippet}</div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div className="hud-card" data-tour="audit-trail">
            <div className="hud-card-header">
              <div className="hud-card-title">
                <History size={15} color="#34d399" />
                <span>Audit & Rollback Trail</span>
              </div>
              <span className="hud-sub">{audits.length} recent</span>
            </div>
            {audits.length === 0 ? (
              <div className="hud-empty">
                No mutations yet. Approved ticket updates appear here with 1-click Rollback.
              </div>
            ) : (
              <div className="audit-list">
                {audits.map((a) => (
                  <div key={a.audit_id} className="audit-item">
                    <div className="audit-top">
                      <span
                        className={`audit-action ${
                          a.action === 'ROLLBACK'
                            ? 'rb'
                            : a.action === 'CREATE'
                            ? 'crt'
                            : a.action === 'DELETE'
                            ? 'del'
                            : 'upd'
                        }`}
                      >
                        #{a.audit_id} {a.action}
                      </span>
                      <button
                        className="citation-link"
                        onClick={() => onSelectIncident?.(a.incident_id)}
                      >
                        {a.incident_id}
                      </button>
                      <span className="audit-actor">by {a.actor}</span>
                      {(a.action === 'UPDATE' || a.action === 'DELETE') && !a.rolled_back && (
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
        </aside>
      </div>
    </div>
  );
}

import React, { useState, useEffect, useRef } from 'react';
import { Bot, Send, Trash2, Sparkles, MessageSquare, Mic } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import VoiceCopilotPanel from './VoiceCopilotPanel';

export default function AIChatInterface({ user, promptInject, onStatsRefresh, onSelectIncident }) {
  const [mode, setMode] = useState('voice'); // 'voice' | 'text'
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const messagesEndRef = useRef(null);

  useEffect(() => {
    if (user?.user_id) {
      fetchHistory();
    }
  }, [user]);

  useEffect(() => {
    if (promptInject) {
      setMode('text');
      sendMessage(promptInject);
    }
  }, [promptInject]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, loading]);

  const fetchHistory = async () => {
    try {
      const res = await fetch(`/api/history/${user.user_id}?limit=50`);
      if (!res.ok) return;
      const data = await res.json();
      if (data.messages && data.messages.length > 0) {
        setMessages(data.messages);
      } else {
        setMessages([
          {
            role: 'assistant',
            content: `Hello ${user.user_name || 'Engineer'}! I am SwarmOps AI powered by Vertex AI (asia-south1). Switch to Live Voice Copilot for real-time Gemini 3.8 Live voice & safe ticket updates, or ask SQL/KB analytics questions here.`,
            route: 'GENERAL',
          },
        ]);
      }
    } catch (err) {
      console.error('Error fetching chat history:', err);
    }
  };

  const handleClearHistory = async () => {
    if (!window.confirm('Are you sure you want to clear all conversation history?')) return;
    try {
      const res = await fetch(`/api/history/${user.user_id}`, { method: 'DELETE' });
      if (res.ok) {
        setMessages([
          {
            role: 'assistant',
            content: 'Conversation history has been cleared. How can I help you today?',
            route: 'GENERAL',
          },
        ]);
      }
    } catch (err) {
      console.error('Error clearing history:', err);
    }
  };

  const sendMessage = async (textToSend) => {
    const questionText = textToSend || input.trim();
    if (!questionText || loading) return;

    if (!textToSend) setInput('');

    setMessages((prev) => [...prev, { role: 'user', content: questionText }]);
    setLoading(true);

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: user.user_id,
          question: questionText,
        }),
      });

      if (!res.ok) {
        throw new Error('Failed to reach SwarmOps Vertex AI backend');
      }

      const data = await res.json();
      setMessages((prev) => [
        ...prev,
        { role: 'assistant', content: data.answer, route: data.route },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: `⚠️ Error: ${err.message}. Verify FastAPI backend and Vertex AI ADC credentials.`,
          route: 'INVALID',
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const presetPrompts = [
    'Can you give me the top 5 critical incidents and short description?',
    'Did we see any incident related to EC2 instance failure before?',
    'How many open incidents are there?',
    'Count of incidents assigned to Arjun Menon',
    'Who opened INC20260465 and when was it opened?',
  ];

  return (
    <div className="ai-interface-container">
      <div className="ai-header">
        <div className="ai-header-left">
          <div className="ai-avatar">
            {mode === 'voice' ? <Mic size={20} /> : <Bot size={20} />}
          </div>
          <div>
            <div className="ai-title">SwarmOps Incident Commander</div>
            <div className="ai-subtitle">
              Vertex AI asia-south1 · gemini-3.8-live Voice + gemini-embedding-001 (768d) + pgvector
            </div>
          </div>
        </div>

        <div className="ai-actions" style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
          <div className="mode-switcher">
            <button
              className={`mode-tab ${mode === 'voice' ? 'active' : ''}`}
              onClick={() => setMode('voice')}
            >
              <Mic size={14} />
              <span>Voice Copilot</span>
            </button>
            <button
              className={`mode-tab ${mode === 'text' ? 'active' : ''}`}
              onClick={() => setMode('text')}
            >
              <MessageSquare size={14} />
              <span>Text Chat</span>
            </button>
          </div>

          {mode === 'text' && (
            <button
              className="btn-clear-chat"
              onClick={handleClearHistory}
              title="Clear conversation history from database"
            >
              <Trash2 size={14} />
              <span>Clear History</span>
            </button>
          )}
        </div>
      </div>

      {mode === 'voice' ? (
        <VoiceCopilotPanel
          user={user}
          onStatsRefresh={onStatsRefresh}
          onSelectIncident={onSelectIncident}
        />
      ) : (
        <>
          <div className="chat-messages">
            {messages.map((msg, index) => (
              <div key={index} className={`message-item ${msg.role}`}>
                <div className="msg-avatar">{msg.role === 'user' ? 'U' : <Bot size={18} />}</div>
                <div className="msg-bubble">
                  {msg.role === 'assistant' && msg.route && (
                    <div className={`route-badge ${msg.route}`}>
                      <Sparkles size={10} style={{ marginRight: '4px' }} />
                      {msg.route} ROUTE
                    </div>
                  )}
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

          <div className="suggestions-bar">
            {presetPrompts.map((prompt, i) => (
              <button key={i} className="suggestion-chip" onClick={() => sendMessage(prompt)}>
                <MessageSquare size={12} style={{ display: 'inline', marginRight: '6px' }} />
                {prompt}
              </button>
            ))}
          </div>

          <form
            className="chat-input-area"
            onSubmit={(e) => {
              e.preventDefault();
              sendMessage();
            }}
          >
            <input
              type="text"
              className="chat-input"
              placeholder="Ask AI assistant about incidents, SOPs, counts, or history..."
              value={input}
              onChange={(e) => setInput(e.target.value)}
            />
            <button type="submit" className="btn-send" disabled={loading || !input.trim()}>
              <span>Send</span>
              <Send size={16} />
            </button>
          </form>
        </>
      )}
    </div>
  );
}

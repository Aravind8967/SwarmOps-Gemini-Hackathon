import React, { useEffect, useState } from 'react';
import { X, Bot, Tag, Edit3, Trash2, MessageSquarePlus, Layers } from 'lucide-react';

export default function IncidentDetailModal({
  incidentId,
  user,
  onClose,
  onAskAI,
  onEditIncident,
  onDeleted,
}) {
  const [incident, setIncident] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const [noteText, setNoteText] = useState('');
  const [noteType, setNoteType] = useState('WORKNOTE');
  const [noteReason, setNoteReason] = useState('');
  const [savingNote, setSavingNote] = useState(false);

  useEffect(() => {
    if (incidentId) fetchDetail();
  }, [incidentId]);

  const fetchDetail = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`/api/incidents/${encodeURIComponent(incidentId)}`);
      if (!res.ok) throw new Error(`Could not fetch details for ${incidentId}`);
      const data = await res.json();
      setIncident(data);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleAddWorknote = async (e) => {
    e.preventDefault();
    if (!noteText.trim() || savingNote) return;
    setSavingNote(true);
    try {
      const res = await fetch(`/api/incidents/${encodeURIComponent(incident.incident_id)}/worknotes`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          worknote: noteText.trim(),
          note_type: noteType,
          reason: noteReason.trim() || undefined,
          author: user?.user_name || 'SRE Engineer',
        }),
      });
      if (!res.ok) {
        const d = await res.json();
        throw new Error(d.detail || 'Failed to add worknote');
      }
      const data = await res.json();
      setIncident((prev) => ({
        ...prev,
        worknotes: [data.worknote, ...(prev.worknotes || [])],
      }));
      setNoteText('');
      setNoteReason('');
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingNote(false);
    }
  };

  const handleDelete = async () => {
    if (!window.confirm(`Delete incident ${incident.incident_id}? This cannot be undone.`)) return;
    try {
      const res = await fetch(`/api/incidents/${encodeURIComponent(incident.incident_id)}`, {
        method: 'DELETE',
      });
      if (!res.ok) throw new Error('Failed to delete incident');
      onDeleted?.(incident.incident_id);
      onClose();
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()} style={{ maxWidth: '880px' }}>
        <div className="modal-header">
          <div className="modal-title">
            <Tag size={20} color="#6366f1" />
            <span>Incident Details: {incidentId}</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {incident && (
              <>
                <button
                  className="tour-btn-sec"
                  onClick={() => {
                    onEditIncident?.(incident);
                    onClose();
                  }}
                >
                  <Edit3 size={14} />
                  <span>Edit / Change State</span>
                </button>
                <button className="btn-reject" onClick={handleDelete}>
                  <Trash2 size={14} />
                  <span>Delete</span>
                </button>
              </>
            )}
            <button className="btn-close" onClick={onClose}>
              <X size={20} />
            </button>
          </div>
        </div>

        <div className="modal-body">
          {loading ? (
            <div style={{ textAlign: 'center', padding: '40px', color: '#9ca3af' }}>
              Loading details for {incidentId}...
            </div>
          ) : error ? (
            <div className="error-banner">{error}</div>
          ) : incident ? (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', marginBottom: '20px' }}>
                <h2 style={{ fontSize: '1.25rem', fontWeight: 600 }}>{incident.short_description}</h2>
                <button
                  className="btn-send"
                  style={{ padding: '8px 16px', fontSize: '0.85rem', flexShrink: 0 }}
                  onClick={() => {
                    onAskAI(`Tell me details and resolution summary for ${incident.incident_id}`);
                    onClose();
                  }}
                >
                  <Bot size={16} />
                  Ask AI About This
                </button>
              </div>

              <div className="detail-grid">
                <div className="detail-item">
                  <div className="detail-label">Status & State</div>
                  <div className="detail-value">{incident.state}</div>
                </div>

                <div className="detail-item">
                  <div className="detail-label">Criticality</div>
                  <div className="detail-value">{incident.criticality_description || `Level ${incident.criticality}`}</div>
                </div>

                <div className="detail-item">
                  <div className="detail-label">Category / Subcategory</div>
                  <div className="detail-value">{incident.category} &rsaquo; {incident.subcategory}</div>
                </div>

                <div className="detail-item">
                  <div className="detail-label">Assigned To</div>
                  <div className="detail-value">{incident.assigned_to || 'Unassigned'} ({incident.assignment_group})</div>
                </div>

                <div className="detail-item">
                  <div className="detail-label">Opened At & By</div>
                  <div className="detail-value">{incident.opened_at || 'N/A'} ({incident.opened_by || 'Unknown'})</div>
                </div>

                <div className="detail-item">
                  <div className="detail-label">Service Affected</div>
                  <div className="detail-value">{incident.service || 'N/A'}</div>
                </div>
              </div>

              <div className="detail-block">
                <div className="detail-label">Full Problem Description</div>
                <p style={{ marginTop: '6px', fontSize: '0.95rem', color: '#e5e7eb' }}>
                  {incident.description || 'No detailed description available.'}
                </p>
              </div>

              {incident.root_cause_analysis && (
                <div className="detail-block" style={{ borderColor: 'rgba(245, 158, 11, 0.3)' }}>
                  <div className="detail-label" style={{ color: '#fbbf24' }}>Root Cause Analysis (RCA)</div>
                  <p style={{ marginTop: '6px', fontSize: '0.95rem', color: '#fef08a' }}>
                    {incident.root_cause_analysis}
                  </p>
                </div>
              )}

              {incident.resolution && (
                <div className="detail-block" style={{ borderColor: 'rgba(16, 185, 129, 0.3)' }}>
                  <div className="detail-label" style={{ color: '#6ee7b7' }}>Resolution / Workaround</div>
                  <p style={{ marginTop: '6px', fontSize: '0.95rem', color: '#d1fae5' }}>
                    {incident.resolution}
                  </p>
                </div>
              )}

              {/* Common Worknotes & State-Transition History (all states) */}
              <div className="detail-block worknotes-section">
                <div className="worknotes-header">
                  <div className="detail-label" style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#a5b4fc' }}>
                    <Layers size={14} />
                    <span>Worknotes, Workarounds & State Reasons (All States)</span>
                  </div>
                  <span className="hud-sub">{(incident.worknotes || []).length} notes</span>
                </div>

                <form onSubmit={handleAddWorknote} className="worknote-form">
                  <div className="worknote-form-row">
                    <select value={noteType} onChange={(e) => setNoteType(e.target.value)}>
                      <option value="WORKNOTE">Worknote (Common)</option>
                      <option value="WORKAROUND">Workaround</option>
                      <option value="RESOLUTION">Resolution Note</option>
                    </select>
                    <input
                      type="text"
                      placeholder="Optional context / reason..."
                      value={noteReason}
                      onChange={(e) => setNoteReason(e.target.value)}
                    />
                  </div>
                  <div className="worknote-form-row">
                    <input
                      type="text"
                      placeholder="Add a worknote or workaround visible across all states..."
                      value={noteText}
                      onChange={(e) => setNoteText(e.target.value)}
                      required
                    />
                    <button type="submit" className="btn-send" style={{ padding: '7px 14px' }} disabled={savingNote}>
                      <MessageSquarePlus size={14} />
                      <span>{savingNote ? 'Adding...' : 'Add Note'}</span>
                    </button>
                  </div>
                </form>

                <div className="worknotes-list">
                  {(incident.worknotes || []).length === 0 ? (
                    <div className="hud-empty">
                      No worknotes yet. Add a note above or update state via Voice/Edit.
                    </div>
                  ) : (
                    incident.worknotes.map((n) => (
                      <div key={n.note_id} className="worknote-item">
                        <div className="worknote-meta">
                          <span className={`note-type-pill ${n.note_type}`}>{n.note_type}</span>
                          {n.state_at_entry && (
                            <span className="note-state-pill">State: {n.state_at_entry}</span>
                          )}
                          <span className="audit-actor">by {n.author}</span>
                          <span className="hud-sub" style={{ marginLeft: 'auto' }}>
                            {String(n.created_at).slice(0, 19).replace('T', ' ')}
                          </span>
                        </div>
                        {n.reason && (
                          <div className="worknote-reason">Reason: {n.reason}</div>
                        )}
                        <div className="worknote-body">{n.worknote}</div>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

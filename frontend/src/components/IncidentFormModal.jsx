import React, { useState } from 'react';
import { X, Save, PlusCircle, AlertTriangle } from 'lucide-react';

const CATEGORIES = ['Cloud', 'Container', 'DevOps', 'Software'];
const STATES = ['Open', 'In Progress', 'Pending', 'Closed'];

export default function IncidentFormModal({ incident, user, onClose, onSaved }) {
  const isEdit = Boolean(incident?.incident_id);
  const originalState = incident?.state || 'Open';

  const [form, setForm] = useState({
    incident_id: incident?.incident_id || '',
    short_description: incident?.short_description || '',
    description: incident?.description || '',
    category: incident?.category || 'Software',
    subcategory: incident?.subcategory || 'Application',
    service: incident?.service || 'Platform',
    assignment_group: incident?.assignment_group || 'SRE Operations',
    assigned_to: incident?.assigned_to || user?.user_name || '',
    criticality: incident?.criticality || 2,
    state: incident?.state || 'Open',
    root_cause_analysis: incident?.root_cause_analysis || '',
    resolution: incident?.resolution || '',
    reason: '',
    worknote: '',
  });

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const stateChanged = isEdit && form.state !== originalState;
  const isClosing = form.state === 'Closed';

  const updateField = (key, value) => {
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');

    if (!form.short_description.trim()) {
      setError('Short description is required.');
      return;
    }

    if (isEdit) {
      if (!form.reason.trim()) {
        setError('Reason is mandatory when updating or changing an incident.');
        return;
      }
      if (!form.worknote.trim() && !(isClosing && form.resolution.trim())) {
        setError(
          isClosing
            ? 'Worknote/workaround or resolution is mandatory when closing an incident.'
            : 'Worknote is mandatory when updating or changing an incident.'
        );
        return;
      }
    }

    setSaving(true);
    try {
      const actor = user?.user_name || 'SRE Engineer';
      const url = isEdit
        ? `/api/incidents/${encodeURIComponent(incident.incident_id)}`
        : '/api/incidents';
      const method = isEdit ? 'PUT' : 'POST';

      const payload = isEdit
        ? {
            short_description: form.short_description,
            description: form.description,
            category: form.category,
            subcategory: form.subcategory,
            service: form.service,
            assignment_group: form.assignment_group,
            assigned_to: form.assigned_to,
            criticality: Number(form.criticality),
            state: form.state,
            root_cause_analysis: form.root_cause_analysis,
            resolution: form.resolution,
            reason: form.reason || undefined,
            worknote: form.worknote || undefined,
            actor,
          }
        : {
            incident_id: form.incident_id.trim() || undefined,
            short_description: form.short_description,
            description: form.description,
            category: form.category,
            subcategory: form.subcategory,
            service: form.service,
            assignment_group: form.assignment_group,
            assigned_to: form.assigned_to,
            criticality: Number(form.criticality),
            state: form.state,
            root_cause_analysis: form.root_cause_analysis || undefined,
            resolution: form.resolution || undefined,
            worknote: form.worknote || undefined,
            actor,
          };

      const res = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'Failed to save incident');
      }
      onSaved?.(data.incident);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()} style={{ maxWidth: '760px' }}>
        <div className="modal-header">
          <div className="modal-title">
            <PlusCircle size={18} color="#818cf8" />
            <span>{isEdit ? `Edit Incident: ${incident.incident_id}` : 'Create New Incident'}</span>
          </div>
          <button className="btn-close" onClick={onClose}>
            <X size={20} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="modal-body crud-form">
          {error && <div className="error-banner">{error}</div>}

          <div className="crud-grid-2">
            {!isEdit && (
              <div className="crud-field">
                <label>Incident ID (optional, auto-generated if blank)</label>
                <input
                  type="text"
                  placeholder="e.g. INC20260901"
                  value={form.incident_id}
                  onChange={(e) => updateField('incident_id', e.target.value)}
                />
              </div>
            )}

            <div className="crud-field">
              <label>State</label>
              <select value={form.state} onChange={(e) => updateField('state', e.target.value)}>
                {STATES.map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>
            </div>

            <div className="crud-field">
              <label>Criticality</label>
              <select
                value={form.criticality}
                onChange={(e) => updateField('criticality', Number(e.target.value))}
              >
                <option value={1}>1 - Critical</option>
                <option value={2}>2 - High</option>
                <option value={3}>3 - Medium</option>
                <option value={4}>4 - Very Low</option>
              </select>
            </div>

            <div className="crud-field">
              <label>Category</label>
              <select value={form.category} onChange={(e) => updateField('category', e.target.value)}>
                {CATEGORIES.map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
            </div>

            <div className="crud-field">
              <label>Service</label>
              <input
                type="text"
                value={form.service}
                onChange={(e) => updateField('service', e.target.value)}
              />
            </div>

            <div className="crud-field">
              <label>Assignment Group</label>
              <input
                type="text"
                value={form.assignment_group}
                onChange={(e) => updateField('assignment_group', e.target.value)}
              />
            </div>

            <div className="crud-field">
              <label>Assigned To</label>
              <input
                type="text"
                value={form.assigned_to}
                onChange={(e) => updateField('assigned_to', e.target.value)}
              />
            </div>
          </div>

          <div className="crud-field">
            <label>Short Description *</label>
            <input
              type="text"
              required
              placeholder="Brief summary of the outage or issue"
              value={form.short_description}
              onChange={(e) => updateField('short_description', e.target.value)}
            />
          </div>

          <div className="crud-field">
            <label>Full Description</label>
            <textarea
              rows={3}
              placeholder="Symptoms, error logs, affected pods/instances..."
              value={form.description}
              onChange={(e) => updateField('description', e.target.value)}
            />
          </div>

          {isEdit ? (
            <div className="state-governance-box">
              <div className="gov-title">
                <AlertTriangle size={15} color="#fbbf24" />
                <span>
                  Mandatory Update Audit ({stateChanged ? `${originalState} → ${form.state}` : 'Reason & Worknote Required'})
                </span>
              </div>
              <div className="crud-field">
                <label>Reason for Update / State Change *</label>
                <input
                  type="text"
                  required
                  placeholder={stateChanged ? `Why is this ticket moving to ${form.state}?` : 'Why is this incident being updated?'}
                  value={form.reason}
                  onChange={(e) => updateField('reason', e.target.value)}
                />
              </div>
              <div className="crud-field">
                <label>{isClosing ? 'Workaround / Worknote *' : 'Worknote / Workaround *'}</label>
                <textarea
                  rows={2}
                  required={!isClosing || !form.resolution.trim()}
                  placeholder="Document worknote, workaround, or action taken..."
                  value={form.worknote}
                  onChange={(e) => updateField('worknote', e.target.value)}
                />
              </div>
            </div>
          ) : (
            <div className="crud-field">
              <label>Initial Worknote (optional)</label>
              <textarea
                rows={2}
                placeholder="Add an initial triage note or workaround..."
                value={form.worknote}
                onChange={(e) => updateField('worknote', e.target.value)}
              />
            </div>
          )}

          <div className="crud-grid-2">
            <div className="crud-field">
              <label>Root Cause Analysis (RCA)</label>
              <textarea
                rows={2}
                value={form.root_cause_analysis}
                onChange={(e) => updateField('root_cause_analysis', e.target.value)}
              />
            </div>

            <div className="crud-field">
              <label>Resolution {isClosing ? '(Required to Close) *' : ''}</label>
              <textarea
                rows={2}
                required={isClosing && !form.worknote.trim()}
                value={form.resolution}
                onChange={(e) => updateField('resolution', e.target.value)}
              />
            </div>
          </div>

          <div className="crud-footer">
            <button type="button" className="tour-btn-sec" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn-send" style={{ padding: '9px 18px' }} disabled={saving}>
              <Save size={15} />
              <span>{saving ? 'Saving...' : isEdit ? 'Save Changes' : 'Create Incident'}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

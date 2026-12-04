import React, { useEffect, useState } from 'react';
import { ChevronLeft, ChevronRight, Compass, X } from 'lucide-react';

const TOUR_STEPS = [
  {
    selector: '[data-tour="kpi-cards"]',
    title: '1. Live Incident KPI Cards',
    description:
      'Track real-time Open, In-Progress, Pending, and Closed ticket counts from PostgreSQL. Click any card to inspect tickets or send an incident straight to the AI.',
  },
  {
    selector: '[data-tour="conversations-sidebar"]',
    title: '2. Multi-Session Conversations',
    description:
      'Create separate incident rooms with "+ New Chat", switch between sessions, click the pencil icon to rename any conversation, or delete old ones. All history is stored in PostgreSQL.',
  },
  {
    selector: '[data-tour="unified-chat"]',
    title: '3. Unified Voice & Text Chat',
    description:
      'Type questions or speak naturally in the exact same conversation thread. Voice transcripts and text analytics share one continuous DB-backed history.',
  },
  {
    selector: '[data-tour="mic-control"]',
    title: '4. Live Voice Mic (Shortcut: Alt + M)',
    description:
      'Press Alt + M anywhere (or click the Mic button) to stream 16kHz audio to Gemini 3.8 Live in asia-south1. Interrupt Gemini mid-sentence anytime for <20ms barge-in!',
  },
  {
    selector: '[data-tour="telemetry-hud"]',
    title: '5. Grounded Citations & Proposal Diffs',
    description:
      'Monitor first-audio latency (ms), inspect 768-dim pgvector SOP/incident citations, and review dry-run Before/After ticket diffs before approving changes.',
  },
  {
    selector: '[data-tour="audit-trail"]',
    title: '6. Immutable Audit & Rollback',
    description:
      'Every approved ticket mutation writes a before/after JSON snapshot to PostgreSQL. Revert any change instantly with one click or by asking Gemini via voice.',
  },
];

export default function GuidedTour({ open, onClose }) {
  const [stepIdx, setStepIdx] = useState(0);
  const [rect, setRect] = useState(null);

  useEffect(() => {
    if (!open) {
      setStepIdx(0);
      return;
    }
    const updateRect = () => {
      const step = TOUR_STEPS[stepIdx];
      const el = document.querySelector(step.selector);
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        setRect(el.getBoundingClientRect());
      } else {
        setRect(null);
      }
    };
    updateRect();
    window.addEventListener('resize', updateRect);
    return () => window.removeEventListener('resize', updateRect);
  }, [open, stepIdx]);

  if (!open) return null;

  const step = TOUR_STEPS[stepIdx];
  const isLast = stepIdx === TOUR_STEPS.length - 1;

  // Position tooltip neatly inside viewport near the highlighted element
  const cardWidth = 340;
  let top = 90;
  let left = Math.max(16, (window.innerWidth - cardWidth) / 2);

  if (rect) {
    const spaceBelow = window.innerHeight - rect.bottom;
    if (spaceBelow > 210) {
      top = rect.bottom + 12;
    } else if (rect.top > 210) {
      top = rect.top - 195;
    } else {
      top = Math.max(70, Math.min(window.innerHeight - 220, rect.top + 16));
    }
    left = Math.max(16, Math.min(window.innerWidth - cardWidth - 16, rect.left + 12));
  }

  return (
    <div className="tour-overlay" role="dialog" aria-label="Interactive Component Tour">
      {rect && (
        <div
          className="tour-spotlight"
          style={{
            top: Math.max(4, rect.top - 4),
            left: Math.max(4, rect.left - 4),
            width: rect.width + 8,
            height: rect.height + 8,
          }}
        />
      )}

      <div className="tour-card" style={{ top, left, width: cardWidth }}>
        <div className="tour-card-header">
          <div className="tour-badge">
            <Compass size={14} />
            <span>
              Guided Tour · {stepIdx + 1} / {TOUR_STEPS.length}
            </span>
          </div>
          <button className="btn-close" onClick={onClose} title="Close Tour">
            <X size={16} />
          </button>
        </div>

        <h3 className="tour-title">{step.title}</h3>
        <p className="tour-desc">{step.description}</p>

        <div className="tour-footer">
          <button className="tour-skip" onClick={onClose}>
            Skip Tour
          </button>
          <div style={{ display: 'flex', gap: '8px' }}>
            {stepIdx > 0 && (
              <button className="tour-btn-sec" onClick={() => setStepIdx((i) => i - 1)}>
                <ChevronLeft size={14} />
                <span>Back</span>
              </button>
            )}
            <button
              className="tour-btn-pri"
              onClick={() => (isLast ? onClose() : setStepIdx((i) => i + 1))}
            >
              <span>{isLast ? 'Finish Tour' : 'Next'}</span>
              {!isLast && <ChevronRight size={14} />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

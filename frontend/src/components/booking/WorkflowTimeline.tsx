import React from 'react';
import { WorkflowEvent } from '@/services/eventService';
import { WorkflowStatus } from '@/types';
import { STATUS } from '@/utils/status';

// LLM recovery event types emitted by the backend monitor
const RECOVERY_EVENT_TYPES = new Set([
  'workflow.step.recovery_attempted',
  'workflow.step.recovery_succeeded',
  'workflow.step.recovery_failed',
]);

interface WorkflowTimelineProps {
  events: WorkflowEvent[];
  status: WorkflowStatus | null;
  isSubscribed: boolean;
  error: Error | null;
}

/** Returns icon, colour, and weight for any event type + status combo. */
function resolveStyle(event: WorkflowEvent): {
  icon: string;
  color: string;
  fontWeight: string;
  badge?: string;
} {
  const type = event.event_type ?? '';

  // ── LLM Recovery events ───────────────────────────────────────
  if (type === 'workflow.step.recovery_attempted') {
    return { icon: '⚡', color: '#f59e0b', fontWeight: 'bold', badge: 'Recovering…' };
  }
  if (type === 'workflow.step.recovery_succeeded') {
    return { icon: '🔄', color: '#10b981', fontWeight: 'bold', badge: 'Recovered' };
  }
  if (type === 'workflow.step.recovery_failed') {
    return { icon: '⚠', color: '#ef4444', fontWeight: 'bold', badge: 'Recovery Failed' };
  }

  // ── Standard step status ──────────────────────────────────────
  if (event.status === 'completed') {
    return { icon: '✔', color: 'var(--color-success)', fontWeight: 'normal' };
  }
  if (event.status === 'running') {
    return { icon: '●', color: 'var(--color-info)', fontWeight: 'bold' };
  }
  if (event.status === 'failed') {
    return { icon: '✕', color: 'var(--color-error)', fontWeight: 'bold' };
  }
  return { icon: '○', color: 'var(--color-text-secondary)', fontWeight: 'normal' };
}

export const WorkflowTimeline: React.FC<WorkflowTimelineProps> = ({
  events,
  status,
  isSubscribed,
  error,
}) => {
  if (!status || status === STATUS.QUEUED) {
    return (
      <div style={{ padding: 'var(--spacing-md) 0' }}>
        <h3 style={{ marginBottom: 'var(--spacing-md)' }}>Execution Timeline</h3>
        <p style={{ color: 'var(--color-text-secondary)' }}>Connecting...</p>
      </div>
    );
  }

  if (events.length === 0) {
    return (
      <div style={{ padding: 'var(--spacing-md) 0' }}>
        <h3 style={{ marginBottom: 'var(--spacing-md)' }}>Execution Timeline</h3>
        <p style={{ color: 'var(--color-text-secondary)' }}>Waiting for events...</p>
        {error && <p style={{ color: 'var(--color-error)' }}>{error.message}</p>}
      </div>
    );
  }

  return (
    <div style={{ padding: 'var(--spacing-md) 0', width: '100%' }}>
      <h3 style={{ marginBottom: 'var(--spacing-md)' }}>Execution Timeline</h3>
      {error && (
        <p style={{ color: 'var(--color-error)', marginBottom: 'var(--spacing-sm)' }}>
          {error.message}
        </p>
      )}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--spacing-sm)' }}>
        {events.map((event, index) => {
          const { icon, color, fontWeight, badge } = resolveStyle(event);
          const isRecovery = RECOVERY_EVENT_TYPES.has(event.event_type ?? '');

          return (
            <div
              key={`${event.step}-${event.event_type ?? 'ev'}-${index}`}
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 'var(--spacing-sm)',
                color,
                fontWeight,
                // Visually indent recovery sub-rows
                paddingLeft: isRecovery ? '28px' : '0',
              }}
            >
              <span style={{ display: 'inline-block', width: '20px', textAlign: 'center', flexShrink: 0 }}>
                {icon}
              </span>
              <span style={{ flex: 1 }}>
                {event.step}
                {badge && (
                  <span
                    style={{
                      marginLeft: '8px',
                      fontSize: '0.72em',
                      padding: '1px 6px',
                      borderRadius: '4px',
                      background: color,
                      color: '#fff',
                      verticalAlign: 'middle',
                      fontWeight: 'bold',
                    }}
                  >
                    {badge}
                  </span>
                )}
                {isRecovery && event.message && (
                  <div
                    style={{
                      fontSize: '0.78em',
                      color: 'var(--color-text-secondary)',
                      marginTop: '2px',
                      whiteSpace: 'pre-wrap',
                    }}
                  >
                    {event.message}
                  </div>
                )}
              </span>
            </div>
          );
        })}
        {isSubscribed && (
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 'var(--spacing-sm)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <span style={{ display: 'inline-block', width: '20px', textAlign: 'center' }}>○</span>
            <span>Receiving updates...</span>
          </div>
        )}
      </div>
    </div>
  );
};

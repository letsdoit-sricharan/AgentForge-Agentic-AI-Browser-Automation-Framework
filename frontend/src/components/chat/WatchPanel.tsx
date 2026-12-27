import React from 'react';
import type { WatchInfo } from '@/types/task';

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : 'not yet');

const OUTCOME: Record<string, string> = {
  not_yet: 'not open yet',
  open: 'open',
  error: 'the check failed',
  stuck: 'the check needed an answer',
};

/** What a watch (M19) is waiting for, and when it last and next looks. */
export const WatchPanel: React.FC<{ watch: WatchInfo }> = ({ watch }) => (
  <section className="watch-panel" aria-label="Watch">
    <strong>Watching{watch.description ? `: ${watch.description}` : ''}</strong>
    <dl>
      <dt>Last check</dt>
      <dd>
        {watch.checking
          ? 'checking now…'
          : watch.last_checked_at
            ? `${when(watch.last_checked_at)}: ${OUTCOME[watch.last_outcome ?? ''] ?? watch.last_outcome ?? ''}`
            : 'not yet'}
      </dd>
      {watch.last_reason && (
        <>
          <dt>Found</dt>
          <dd>{watch.last_reason}</dd>
        </>
      )}
      <dt>Next check</dt>
      <dd>{watch.checking ? 'after this one' : when(watch.next_check_at)}</dd>
      <dt>Until</dt>
      <dd>{when(watch.expires_at)}</dd>
    </dl>
    <p className="muted">I&apos;ll tell you with the bell at the top when tickets open, then show the shows to choose from. Nothing is booked without you.</p>
  </section>
);

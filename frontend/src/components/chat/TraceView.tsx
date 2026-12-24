import React, { useState } from 'react';
import { errorMessage } from '@/api/client';
import { tasksApi } from '@/api/tasks';
import type { JobTrace, TaskTrace } from '@/types/task';
import { humanize } from './format';

const time = (at: string | null) => (at ? new Date(at).toLocaleTimeString() : '');

const Usage: React.FC<{ job: JobTrace }> = ({ job }) => {
  const { usage, limits } = job;
  return (
    <p className="muted trace-usage">
      Ran {usage.run_seconds.toFixed(1)} s of {limits.run_seconds?.max ?? '?'} s · {usage.llm_calls} of{' '}
      {limits.llm_calls?.max ?? '?'} LLM calls · ${usage.llm_cost_usd.toFixed(4)} of $
      {(limits.llm_cost_usd?.max ?? 0).toFixed(2)}
    </p>
  );
};

/** What happened in each job of the task, line by line (loaded when opened). */
export const TraceView: React.FC<{ taskId: string }> = ({ taskId }) => {
  const [trace, setTrace] = useState<TaskTrace | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setTrace(await tasksApi.trace(taskId));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <details
      className="trace"
      onToggle={(e) => {
        if ((e.currentTarget as HTMLDetailsElement).open) void load();
      }}
    >
      <summary>What happened</summary>
      {loading && <p className="muted">Loading…</p>}
      {error && (
        <p className="muted" role="alert">
          Could not load the trace: {error}
        </p>
      )}
      {trace?.jobs.map((job) => (
        <section key={job.job_id} aria-label={`Trace of ${humanize(job.workflow)}`}>
          <h3>
            {humanize(job.workflow)} <span className="muted">({job.state.toLowerCase()})</span>
          </h3>
          <Usage job={job} />
          <ol className="trace-lines">
            {job.timeline.map((entry, i) => (
              <li key={i} className={`trace-${entry.kind}`}>
                <time className="muted">{time(entry.at)}</time> {entry.text}
              </li>
            ))}
          </ol>
        </section>
      ))}
      {trace && (
        <button type="button" className="btn btn-ghost" onClick={() => void load()} disabled={loading}>
          Refresh
        </button>
      )}
    </details>
  );
};

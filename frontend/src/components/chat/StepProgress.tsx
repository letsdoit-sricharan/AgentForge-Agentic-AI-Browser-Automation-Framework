import React from 'react';
import { apiUrl } from '@/api/client';
import { STATUS_TEXT, humanize, stepRows } from '@/components/chat/format';
import type { Screenshot, StepEvent, TaskView } from '@/types/task';

interface StepProgressProps {
  task: TaskView;
  steps: StepEvent[];
  screenshots: Screenshot[];
}

export const StepProgress: React.FC<StepProgressProps> = ({ task, steps, screenshots }) => {
  const jobs = [
    { id: task.explore_job_id, title: 'Looking up' },
    { id: task.commit_job_id, title: 'Your choice' },
  ].filter((j): j is { id: string; title: string } => !!j.id);
  const latest = screenshots[screenshots.length - 1];

  if (jobs.length === 0) return null;
  return (
    <section className="progress" aria-label="Progress">
      {jobs.map((job) => {
        const rows = stepRows(steps.filter((s) => s.job_id === job.id));
        const shots = screenshots.filter((s) => s.job_id === job.id);
        return (
          <div key={job.id} className="progress-job">
            <h3>{job.title}</h3>
            {rows.length === 0 ? (
              <p className="muted">No steps yet.</p>
            ) : (
              <ol className="steps">
                {rows.map((r) => (
                  <li key={r.step} className={`step step-${r.status}`} title={r.message ?? undefined}>
                    <span className="step-name">{humanize(r.step)}</span>
                    <span className="step-status">{STATUS_TEXT[r.status]}</span>
                  </li>
                ))}
              </ol>
            )}
            {shots.length > 0 && (
              <div className="thumbs" aria-label={`Screenshots: ${job.title}`}>
                {shots.map((s) => (
                  <a key={s.index} href={apiUrl(s.url)} target="_blank" rel="noreferrer">
                    <img src={apiUrl(s.url)} alt={`Screenshot after ${humanize(s.step)}`} loading="lazy" />
                  </a>
                ))}
              </div>
            )}
          </div>
        );
      })}
      {latest && (
        <figure className="latest-shot">
          <img src={apiUrl(latest.url)} alt={`Latest screenshot: ${humanize(latest.step)}`} />
          <figcaption className="muted">Latest: {humanize(latest.step)}</figcaption>
        </figure>
      )}
    </section>
  );
};

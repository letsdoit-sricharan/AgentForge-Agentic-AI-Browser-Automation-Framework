import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { tasksApi } from '@/api/tasks';
import { TraceView } from '@/components/chat/TraceView';
import type { TaskTrace } from '@/types/task';

const TRACE: TaskTrace = {
  task_id: 't1',
  jobs: [
    {
      job_id: 'j1',
      plugin: 'bookmyshow',
      workflow: 'commit_workflow',
      state: 'FAILED',
      dry_run: false,
      usage: { runs: 1, run_seconds: 12.34, llm_calls: 2, llm_tokens: 240, llm_cost_usd: 0 },
      limits: { run_seconds: { used: 12.34, max: 600 }, llm_calls: { used: 2, max: 10 }, llm_cost_usd: { used: 0, max: 0.05 } },
      timeline: [
        { at: '2026-12-24T10:00:00+00:00', kind: 'state', step: null, text: 'QUEUED: submitted', data: {} },
        { at: '2026-12-24T10:00:01+00:00', kind: 'step_skipped', step: 'contact_details', text: "Step 'contact_details' skipped: it already took effect for this job.", data: {} },
        { at: '2026-12-24T10:00:02+00:00', kind: 'limit_reached', step: null, text: 'Limit reached: The job reached its time limit (600 s of running).', data: {} },
      ],
      screenshots: [],
    },
  ],
};

afterEach(() => vi.restoreAllMocks());

describe('TraceView', () => {
  it('loads the trace only when opened and shows each job line by line', async () => {
    const trace = vi.spyOn(tasksApi, 'trace').mockResolvedValue(TRACE);
    render(<TraceView taskId="t1" />);
    expect(trace).not.toHaveBeenCalled();

    await userEvent.click(screen.getByText('What happened'));
    const job = await screen.findByRole('region', { name: 'Trace of commit workflow' });
    expect(trace).toHaveBeenCalledWith('t1');
    expect(within(job).getByText(/\(failed\)/)).toBeTruthy();
    expect(within(job).getByText(/Ran 12\.3 s of 600 s · 2 of 10 LLM calls · \$0\.0000 of \$0\.05/)).toBeTruthy();
    const lines = within(job).getAllByRole('listitem').map((li) => li.textContent ?? '');
    expect(lines).toHaveLength(3);
    expect(lines[1]).toContain("Step 'contact_details' skipped");
    expect(within(job).getAllByRole('listitem')[2].className).toBe('trace-limit_reached');

    await userEvent.click(screen.getByText('What happened')); // closing it loads nothing
    await waitFor(() => expect((screen.getByText('What happened').parentElement as HTMLDetailsElement).open).toBe(false));
    expect(trace).toHaveBeenCalledTimes(1);
  });

  it('says so when the trace cannot be loaded', async () => {
    vi.spyOn(tasksApi, 'trace').mockRejectedValue(new Error('offline'));
    render(<TraceView taskId="t1" />);
    await userEvent.click(screen.getByText('What happened'));
    expect((await screen.findByRole('alert')).textContent).toContain('Could not load the trace');
  });
});

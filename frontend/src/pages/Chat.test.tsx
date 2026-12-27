import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosHeaders } from 'axios';
import { MemoryRouter, useLocation, useRoutes } from 'react-router-dom';
import { routeConfig } from '@/app/routes';
import { notificationsApi } from '@/api/notifications';
import { localToday, tasksApi } from '@/api/tasks';
import { errorMessage } from '@/api/client';
import { FakeEventSource } from '@/test/setup';
import { awaitingApproval, choosing, committing, exploring, makeTask } from '@/test/fixtures';
import type { PluginInfo } from '@/types/task';

const PLUGINS: PluginInfo[] = [
  {
    id: 'bookmyshow',
    name: 'bookmyshow',
    description: 'Movie tickets',
    version: '2.0.0',
    enabled: true,
    default_workflow: 'explore_workflow',
    workflows: [
      { name: 'explore_workflow', description: '', irreversible_steps: [], read_only: true },
      { name: 'commit_workflow', description: '', irreversible_steps: ['contact_details', 'verify_booking'], read_only: false },
    ],
    keywords: [],
    examples: ['2 tickets for Interstellar in Chennai tomorrow'],
    conversational: true,
    commit_workflow: 'commit_workflow',
  },
];

const apiError = (status: number, detail: unknown) =>
  new AxiosError('failed', String(status), undefined, undefined, {
    status,
    statusText: '',
    data: { detail },
    headers: {},
    config: { headers: new AxiosHeaders() },
  });

const mocks = () => ({
  plugins: vi.spyOn(tasksApi, 'plugins').mockResolvedValue(PLUGINS),
  start: vi.spyOn(tasksApi, 'start'),
  get: vi.spyOn(tasksApi, 'get'),
  answer: vi.spyOn(tasksApi, 'answer'),
  choose: vi.spyOn(tasksApi, 'choose'),
  approve: vi.spyOn(tasksApi, 'approve'),
  cancel: vi.spyOn(tasksApi, 'cancel'),
  screenshots: vi.spyOn(tasksApi, 'screenshots').mockResolvedValue([]),
  notifications: vi.spyOn(notificationsApi, 'list').mockResolvedValue({ unread: 0, items: [] }),
});

let api: ReturnType<typeof mocks>;
beforeEach(() => {
  api = mocks();
});
afterEach(() => vi.restoreAllMocks());

// A plain MemoryRouter with the app's routes: the data router builds fetch
// Requests with jsdom's AbortSignal, which Node's fetch refuses.
const at = { pathname: '' };
const Routes = () => useRoutes(routeConfig);
const Where = () => {
  at.pathname = useLocation().pathname;
  return null;
};
const renderAt = (path: string) => {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes />
      <Where />
    </MemoryRouter>,
  );
  return at;
};

const stream = async () => {
  await waitFor(() => expect(FakeEventSource.latest()).toBeDefined());
  return FakeEventSource.latest()!;
};

const stage = () => screen.getByTestId('stage').textContent;

describe('Chat: from a request to the approval screen', () => {
  it('asks, explores with live steps, offers options, and stops at the approval dialog', async () => {
    api.start.mockResolvedValue(makeTask());
    api.get.mockResolvedValue(makeTask());
    const router = renderAt('/');

    await userEvent.type(screen.getByLabelText('Your request'), 'I want to watch Interstellar in Chennai{enter}');
    expect(api.start).toHaveBeenCalledWith('I want to watch Interstellar in Chennai');
    await waitFor(() => expect(router.pathname).toBe('/tasks/task-1'));
    expect(stage()).toBe('Needs your answer');

    // Answer: the job starts; the page follows its stream.
    api.answer.mockResolvedValue(exploring());
    await userEvent.type(screen.getByLabelText('Your answer'), 'tomorrow, 2 tickets{enter}');
    expect(api.answer).toHaveBeenCalledWith('task-1', 'tomorrow, 2 tickets');
    const source = await stream();
    expect(source.url).toBe('/api/tasks/task-1/stream');
    expect(screen.queryByLabelText('Your answer')).toBeNull(); // nothing to answer while it works

    act(() => {
      source.emit('step', { job_id: 'job-x', step: 'collect_options', event_type: 'workflow.task.started', timestamp: 't1', message: null });
      source.emit('screenshot', { job_id: 'job-x', index: 0, step: 'open_home', url: '/api/tasks/task-1/screenshots/job-x/0' });
    });
    expect(screen.getByRole('region', { name: 'Progress' }).textContent).toContain('collect options');
    expect(screen.getByRole('img', { name: 'Screenshot after open home' })).toBeTruthy();

    act(() => source.emit('task', choosing()));
    expect(stage()).toBe('Choose an option');
    expect(source.closed).toBe(true); // not working any more: the stream is closed

    // Choose seats with the dry run turned off: a real commit, which must ask for approval.
    api.choose.mockResolvedValue(committing());
    const card = screen.getByRole('article', { name: /Starlight/ });
    await userEvent.click(within(card).getByRole('button', { name: 'Choose seats' }));
    await userEvent.click(screen.getByRole('checkbox', { name: /Dry run/ }));
    await userEvent.click(screen.getByRole('button', { name: /L5, L6/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Continue with these seats' }));
    expect(api.choose).toHaveBeenCalledWith('task-1', 'opt-star-1930', ['L5', 'L6'], false);

    const commit = await waitFor(() => {
      const s = FakeEventSource.latest()!;
      expect(s.closed).toBe(false);
      return s;
    });
    expect(screen.queryByRole('dialog')).toBeNull(); // approving ahead is not offered as the dialog
    act(() => commit.emit('task', awaitingApproval()));
    const dialog = screen.getByRole('dialog', { name: 'Approve the next step?' });
    expect(dialog.textContent).toContain('L5, L6');
    expect(stage()).toBe('Needs your approval');

    // "Decide later" closes the dialog without deciding; it can be reopened.
    await userEvent.click(within(dialog).getByRole('button', { name: 'Decide later' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Review the approval' }));
    expect(api.approve).not.toHaveBeenCalled();

    api.approve.mockResolvedValue(committing({ job: { ...committing().job!, approved: true } }));
    await userEvent.click(screen.getByRole('checkbox', { name: /I understand/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(api.approve).toHaveBeenCalledWith('task-1');
  });

  it('sends the user\'s own date with the request', () => {
    expect(localToday(new Date(2026, 0, 5))).toBe('2026-01-05');
    expect(localToday(new Date(2026, 11, 31, 23, 59))).toBe('2026-12-31');
  });

  it('offers the plugins\' examples on the empty page', async () => {
    renderAt('/');
    const example = await screen.findByRole('button', { name: '2 tickets for Interstellar in Chennai tomorrow' });
    await userEvent.click(example);
    expect((screen.getByLabelText('Your request') as HTMLInputElement).value).toBe('2 tickets for Interstellar in Chennai tomorrow');
  });
});

describe('Chat: errors, cancel and reconnects', () => {
  it('shows the server\'s reason when an answer is refused, and the question stays open', async () => {
    api.get.mockResolvedValue(makeTask());
    api.answer.mockRejectedValue(apiError(422, "I can't use that: earliest_time is after latest_time."));
    renderAt('/tasks/task-1');
    await userEvent.type(await screen.findByLabelText('Your answer'), 'after 9 pm before 6 pm{enter}');
    expect((await screen.findByRole('alert')).textContent).toContain('earliest_time is after latest_time');
    expect(screen.getByLabelText('Your answer')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('cancels when cancel is an allowed action, and offers no cancel when it is not', async () => {
    api.get.mockResolvedValue(choosing());
    api.cancel.mockResolvedValue(choosing({ stage: 'CANCELLED', final: true, reply: 'Cancelled.', actions: [] }));
    renderAt('/tasks/task-1');
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    expect(api.cancel).toHaveBeenCalledWith('task-1');
    await waitFor(() => expect(stage()).toBe('Cancelled'));
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
    expect(screen.getByRole('region', { name: 'Result' }).textContent).toContain('Cancelled');
  });

  it('reconnects when the stream drops while the job still runs, and stops once it is done', async () => {
    api.get.mockResolvedValue(exploring());
    renderAt('/tasks/task-1');
    const first = await stream();
    act(() => first.fail());
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(2), { timeout: 3000 });
    expect(first.closed).toBe(true);

    api.get.mockResolvedValue(choosing());
    act(() => FakeEventSource.latest()!.fail());
    await waitFor(() => expect(stage()).toBe('Choose an option'), { timeout: 3000 });
    await new Promise((r) => setTimeout(r, 1200));
    expect(FakeEventSource.instances.length).toBe(2);
  });

  it('replays a finished task\'s steps once when it is opened again, and loads its screenshots', async () => {
    const done = choosing({ stage: 'DONE', final: true, options: [], actions: [], reply: 'Done.' });
    api.get.mockResolvedValue(done);
    api.screenshots.mockResolvedValue([{ job_id: 'job-x', index: 0, step: 'end', url: '/api/tasks/task-1/screenshots/job-x/0' }]);
    renderAt('/tasks/task-1');
    const replay = await stream();
    act(() => {
      replay.emit('step', { job_id: 'job-x', step: 'collect_options', event_type: 'workflow.task.completed', timestamp: 't', message: null });
      replay.emit('task', done);
      replay.fail(); // the server ends the stream
    });
    expect(screen.getByRole('region', { name: 'Progress' }).textContent).toContain('collect options');
    expect(await screen.findByRole('img', { name: 'Screenshot after end' })).toBeTruthy();
    await new Promise((r) => setTimeout(r, 1200));
    expect(FakeEventSource.instances.length).toBe(1);
  });

  it('ignores a duplicate step from a replayed stream', async () => {
    api.get.mockResolvedValue(exploring());
    renderAt('/tasks/task-1');
    const source = await stream();
    const step = { job_id: 'job-x', step: 'open_home', event_type: 'workflow.task.completed', timestamp: 't1', message: null };
    act(() => {
      source.emit('step', step);
      source.emit('step', step);
    });
    expect(screen.getAllByText('open home')).toHaveLength(1);
  });

  it('says so when a task cannot be loaded', async () => {
    api.get.mockRejectedValue(apiError(404, "Task 'nope' not found."));
    renderAt('/tasks/nope');
    expect((await screen.findByRole('alert')).textContent).toContain("Task 'nope' not found.");
  });
});

describe('errorMessage', () => {
  it('uses the API detail, joins validation errors, and names a lost connection', () => {
    expect(errorMessage(apiError(409, 'The task is DONE; there is nothing to approve.'))).toBe(
      'The task is DONE; there is nothing to approve.',
    );
    expect(errorMessage(apiError(422, [{ msg: 'Field required' }, { msg: 'Too long' }]))).toBe('Field required; Too long');
    expect(errorMessage(new AxiosError('Network Error'))).toBe('Cannot reach the AgentForge server.');
    expect(errorMessage(new Error('boom'))).toBe('boom');
  });
});

describe('Plugins page', () => {
  it('lists the manifests: workflows, what needs approval, and examples that start a request', async () => {
    const router = renderAt('/plugins');
    const card = await screen.findByRole('article', { name: 'bookmyshow' });
    expect(card.textContent).toContain('explore_workflow');
    expect(card.textContent).toContain('read-only');
    expect(card.textContent).toContain('asks approval before: contact_details, verify_booking');
    await userEvent.click(within(card).getByRole('button', { name: '2 tickets for Interstellar in Chennai tomorrow' }));
    expect(router.pathname).toBe('/');
    expect((screen.getByLabelText('Your request') as HTMLInputElement).value).toBe('2 tickets for Interstellar in Chennai tomorrow');
  });
});


describe('Chat: watching (M19)', () => {
  const watching = (over: Partial<NonNullable<ReturnType<typeof makeTask>['watch']>> = {}) =>
    makeTask({
      stage: 'WATCHING',
      reply: "I'll check every 30 minutes and tell you here as soon as tickets for Dune in Mumbai on Tue 5 Jan are open.",
      question: null,
      actions: ['cancel'],
      messages: [
        { role: 'user', text: 'Tell me when tickets open for Dune in Mumbai on 5 Jan' },
        { role: 'assistant', text: "I'll check every 30 minutes and tell you here as soon as tickets are open." },
      ],
      watch: {
        id: 'w1',
        status: 'ACTIVE',
        description: 'Dune in Mumbai on Tue 5 Jan',
        interval_seconds: 1800,
        next_check_at: '2026-12-27T10:30:00+00:00',
        expires_at: '2027-01-06T00:00:00+00:00',
        checking: false,
        checks: 1,
        errors_in_row: 0,
        last_checked_at: '2026-12-27T10:00:00+00:00',
        last_outcome: 'not_yet',
        last_reason: '2027-01-05 is not open for booking yet.',
        ...over,
      },
    });

  it('shows what is watched and stops it', async () => {
    api.get.mockResolvedValue(watching());
    renderAt('/tasks/task-1');
    await waitFor(() => expect(stage()).toBe('Watching'));
    const panel = screen.getByRole('region', { name: 'Watch' });
    expect(panel.textContent).toContain('Dune in Mumbai on Tue 5 Jan');
    expect(panel.textContent).toContain('not open yet');
    expect(panel.textContent).toContain('2027-01-05 is not open for booking yet.');
    expect(screen.queryByLabelText('Your answer')).toBeNull();

    api.cancel.mockResolvedValue(makeTask({ stage: 'CANCELLED', final: true, actions: [], question: null, reply: 'Stopped watching.' }));
    await userEvent.click(screen.getByRole('button', { name: 'Stop watching' }));
    expect(api.cancel).toHaveBeenCalledWith('task-1');
    await waitFor(() => expect(stage()).toBe('Cancelled'));
    expect(screen.queryByRole('region', { name: 'Watch' })).toBeNull();
  });

  it('reads the task again while watching and follows the explore once it fires', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      api.get.mockResolvedValue(watching());
      renderAt('/tasks/task-1');
      await waitFor(() => expect(stage()).toBe('Watching'));
      const replay = await stream(); // a task that is not working is streamed once, to replay its steps
      act(() => replay.emit('task', watching()));
      api.get.mockResolvedValue(exploring());
      await act(async () => {
        vi.advanceTimersByTime(30_000);
      });
      await waitFor(() => expect(stage()).toBe('Looking up'));
      await waitFor(() => expect(FakeEventSource.latest()).not.toBe(replay)); // the explore is followed live
      expect(FakeEventSource.latest()!.url).toBe('/api/tasks/task-1/stream');
    } finally {
      vi.useRealTimers();
    }
  });
});

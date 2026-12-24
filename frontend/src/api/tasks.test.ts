import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { apiClient } from '@/api/client';
import { localToday, streamTask, tasksApi } from '@/api/tasks';
import { useTask } from '@/hooks/useTask';
import { FakeEventSource } from '@/test/setup';
import { exploring } from '@/test/fixtures';

afterEach(() => vi.restoreAllMocks());

const reply = <T,>(data: T) => Promise.resolve({ data } as never);

describe('tasksApi: what is sent', () => {
  it('starts a task with the message and the user\'s own date', async () => {
    const post = vi.spyOn(apiClient, 'post').mockImplementation(() => reply({}));
    await tasksApi.start('2 tickets tomorrow');
    expect(post).toHaveBeenCalledWith('/api/tasks', { message: '2 tickets tomorrow', today: localToday() });
  });

  it('sends answers, choices (with the dry-run flag), approvals and cancels to the task', async () => {
    const post = vi.spyOn(apiClient, 'post').mockImplementation(() => reply({}));
    await tasksApi.answer('t1', 'tomorrow');
    await tasksApi.choose('t1', 'opt-1', ['L5', 'L6'], false);
    await tasksApi.choose('t1', 'opt-1', ['L5'], true);
    await tasksApi.approve('t1');
    await tasksApi.cancel('t1');
    expect(post.mock.calls).toEqual([
      ['/api/tasks/t1/answer', { answer: 'tomorrow' }],
      ['/api/tasks/t1/choose', { option_id: 'opt-1', choice: ['L5', 'L6'], dry_run: false }],
      ['/api/tasks/t1/choose', { option_id: 'opt-1', choice: ['L5'], dry_run: true }],
      ['/api/tasks/t1/approve'],
      ['/api/tasks/t1/cancel'],
    ]);
  });

  it('reads the task, its screenshots and the plugins', async () => {
    const get = vi.spyOn(apiClient, 'get').mockImplementation(() => reply([]));
    await tasksApi.get('t1');
    await tasksApi.screenshots('t1');
    await tasksApi.plugins();
    expect(get.mock.calls.map((c) => c[0])).toEqual(['/api/tasks/t1', '/api/tasks/t1/screenshots', '/api/plugins']);
  });
});

describe('streamTask', () => {
  it('passes each kind of event to its handler, skips a malformed one, and closes on error', () => {
    const handlers = { onTask: vi.fn(), onStep: vi.fn(), onScreenshot: vi.fn(), onError: vi.fn() };
    const close = streamTask('t1', handlers);
    const source = FakeEventSource.latest()!;
    expect(source.url).toBe('/api/tasks/t1/stream');
    source.emit('step', { step: 'a' });
    source.emit('screenshot', { index: 0 });
    source.emit('task', { request_id: 't1' });
    // A malformed event: the parse fails and nothing is called.
    const listeners = (source as unknown as { listeners: Map<string, ((e: MessageEvent) => void)[]> }).listeners;
    listeners.get('task')![0](new MessageEvent('task', { data: '{not json' }));
    expect(handlers.onStep).toHaveBeenCalledWith({ step: 'a' });
    expect(handlers.onScreenshot).toHaveBeenCalledWith({ index: 0 });
    expect(handlers.onTask).toHaveBeenCalledTimes(1);
    source.fail();
    expect(source.closed).toBe(true);
    expect(handlers.onError).toHaveBeenCalledTimes(1);
    close();
  });
});

describe('useTask', () => {
  it('keeps each step event once when a reconnected stream replays it', async () => {
    vi.spyOn(tasksApi, 'get').mockResolvedValue(exploring());
    vi.spyOn(tasksApi, 'screenshots').mockResolvedValue([]);
    const { result } = renderHook(() => useTask('task-1'));
    await waitFor(() => expect(FakeEventSource.latest()).toBeDefined());
    const step = { job_id: 'job-x', step: 'open_home', event_type: 'workflow.task.completed', timestamp: 't1', message: null };
    act(() => {
      FakeEventSource.latest()!.emit('step', step);
      FakeEventSource.latest()!.emit('step', step);
      FakeEventSource.latest()!.emit('step', { ...step, timestamp: 't2' });
      FakeEventSource.latest()!.emit('screenshot', { job_id: 'job-x', index: 0, step: 'open_home', url: '/u' });
      FakeEventSource.latest()!.emit('screenshot', { job_id: 'job-x', index: 0, step: 'open_home', url: '/u' });
    });
    expect(result.current.steps.map((s) => s.timestamp)).toEqual(['t1', 't2']);
    expect(result.current.screenshots).toHaveLength(1);
  });
});

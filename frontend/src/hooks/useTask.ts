import { useCallback, useEffect, useRef, useState } from 'react';
import { errorMessage } from '@/api/client';
import { streamTask, tasksApi } from '@/api/tasks';
import { WORKING_STAGES, type Screenshot, type StepEvent, type TaskView } from '@/types/task';

const RECONNECT_MS = 1000;
/** How often a watched task (M19) is read again, to see it move on when tickets open. */
export const WATCH_REFRESH_MS = 30_000;

const stepKey = (s: StepEvent) => `${s.job_id}|${s.step}|${s.event_type}|${s.timestamp}`;
const shotKey = (s: Screenshot) => `${s.job_id}|${s.index}`;

export interface UseTask {
  task: TaskView | null;
  steps: StepEvent[];
  screenshots: Screenshot[];
  busy: boolean;
  error: string | null;
  working: boolean;
  start: (message: string) => Promise<TaskView | null>;
  answer: (text: string) => Promise<void>;
  choose: (optionId: string, seats: string[], dryRun: boolean) => Promise<void>;
  approve: () => Promise<void>;
  cancel: () => Promise<void>;
  clearError: () => void;
}

/**
 * One conversation with the agent. The server decides the stage and the
 * allowed actions; this hook only sends what the user did and follows the
 * progress stream while a job runs.
 */
export const useTask = (taskId: string | null): UseTask => {
  const [task, setTask] = useState<TaskView | null>(null);
  const [steps, setSteps] = useState<StepEvent[]>([]);
  const [screenshots, setScreenshots] = useState<Screenshot[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [epoch, setEpoch] = useState(0); // bumped to reopen the stream
  const current = useRef<string | null>(taskId);

  const addSteps = useCallback((more: StepEvent[]) => {
    setSteps((prev) => {
      const seen = new Set(prev.map(stepKey));
      const fresh = more.filter((s) => !seen.has(stepKey(s)));
      return fresh.length ? [...prev, ...fresh] : prev;
    });
  }, []);

  const addShots = useCallback((more: Screenshot[]) => {
    setScreenshots((prev) => {
      const seen = new Set(prev.map(shotKey));
      const fresh = more.filter((s) => !seen.has(shotKey(s)));
      return fresh.length ? [...prev, ...fresh].sort((a, b) =>
        a.job_id === b.job_id ? a.index - b.index : 0) : prev;
    });
  }, []);

  // Load the task when the id changes (also after a page reload).
  useEffect(() => {
    current.current = taskId;
    setSteps([]);
    setScreenshots([]);
    setError(null);
    if (!taskId) {
      setTask(null);
      return;
    }
    let live = true;
    setTask((prev) => (prev?.request_id === taskId ? prev : null));
    tasksApi
      .get(taskId)
      .then((t) => live && setTask(t))
      .catch((err) => live && setError(errorMessage(err)));
    tasksApi
      .screenshots(taskId)
      .then((s) => live && addShots(s))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [taskId, addShots]);

  const working = !!task && WORKING_STAGES.includes(task.stage);
  const loaded = !!task && task.request_id === taskId;
  const replayed = useRef<string | null>(null);

  // Follow the stream while a job runs. It ends when the user is needed; if
  // it drops while the task is still working, refetch and reconnect. A task
  // that is not working is streamed once, which replays its steps.
  useEffect(() => {
    if (!taskId || !loaded) return;
    if (!working && replayed.current === taskId) return;
    replayed.current = taskId;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const close = streamTask(taskId, {
      onTask: (t) => current.current === t.request_id && setTask(t),
      onStep: (s) => addSteps([s]),
      onScreenshot: (s) => addShots([s]),
      onError: () => {
        timer = setTimeout(() => {
          tasksApi
            .get(taskId)
            .then((t) => {
              if (current.current !== taskId) return;
              setTask(t);
              if (WORKING_STAGES.includes(t.stage)) setEpoch((n) => n + 1);
            })
            .catch((err) => setError(errorMessage(err)));
        }, RECONNECT_MS);
      },
    });
    return () => {
      close();
      if (timer) clearTimeout(timer);
    };
  }, [taskId, loaded, working, epoch, addSteps, addShots]);

  // While watching nothing streams: read the task now and then. When the
  // watch fires the stage becomes EXPLORING and the stream above takes over.
  const watching = loaded && task?.stage === 'WATCHING';
  useEffect(() => {
    if (!taskId || !watching) return;
    const timer = setInterval(() => {
      tasksApi
        .get(taskId)
        .then((t) => current.current === t.request_id && setTask(t))
        .catch(() => undefined);
    }, WATCH_REFRESH_MS);
    return () => clearInterval(timer);
  }, [taskId, watching]);

  const run = useCallback(async (call: () => Promise<TaskView>): Promise<TaskView | null> => {
    setBusy(true);
    setError(null);
    try {
      const t = await call();
      setTask(t);
      return t;
    } catch (err) {
      setError(errorMessage(err));
      return null;
    } finally {
      setBusy(false);
    }
  }, []);

  const start = useCallback((message: string) => run(() => tasksApi.start(message)), [run]);

  const withTask = useCallback(
    (call: (id: string) => Promise<TaskView>) => async () => {
      if (task) await run(() => call(task.request_id));
    },
    [task, run],
  );

  return {
    task,
    steps,
    screenshots,
    busy,
    error,
    working,
    start,
    answer: (text) => withTask((id) => tasksApi.answer(id, text))(),
    choose: (optionId, seats, dryRun) => withTask((id) => tasksApi.choose(id, optionId, seats, dryRun))(),
    approve: withTask((id) => tasksApi.approve(id)),
    cancel: withTask((id) => tasksApi.cancel(id)),
    clearError: () => setError(null),
  };
};

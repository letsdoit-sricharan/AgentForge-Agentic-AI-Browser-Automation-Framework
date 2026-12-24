import { apiClient, apiUrl } from '@/api/client';
import type { PluginInfo, Screenshot, StepEvent, TaskTrace, TaskView } from '@/types/task';

/** Today's date where the user is (YYYY-MM-DD), so "tomorrow" means their tomorrow. */
export const localToday = (now: Date = new Date()): string => {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
};

const base = '/api/tasks';

export const tasksApi = {
  start: async (message: string): Promise<TaskView> =>
    (await apiClient.post(base, { message, today: localToday() })).data,

  get: async (id: string): Promise<TaskView> => (await apiClient.get(`${base}/${id}`)).data,

  answer: async (id: string, answer: string): Promise<TaskView> =>
    (await apiClient.post(`${base}/${id}/answer`, { answer })).data,

  choose: async (id: string, optionId: string, choice: string[], dryRun: boolean): Promise<TaskView> =>
    (await apiClient.post(`${base}/${id}/choose`, { option_id: optionId, choice, dry_run: dryRun })).data,

  approve: async (id: string): Promise<TaskView> => (await apiClient.post(`${base}/${id}/approve`)).data,

  cancel: async (id: string): Promise<TaskView> => (await apiClient.post(`${base}/${id}/cancel`)).data,

  screenshots: async (id: string): Promise<Screenshot[]> =>
    (await apiClient.get(`${base}/${id}/screenshots`)).data,

  trace: async (id: string): Promise<TaskTrace> => (await apiClient.get(`${base}/${id}/trace`)).data,

  plugins: async (): Promise<PluginInfo[]> => (await apiClient.get('/api/plugins')).data,
};

export interface StreamHandlers {
  onTask: (task: TaskView) => void;
  onStep: (step: StepEvent) => void;
  onScreenshot: (shot: Screenshot) => void;
  onError: () => void;
}

/** Live progress of a task (server-sent events). Returns a function that closes it. */
export const streamTask = (id: string, handlers: StreamHandlers): (() => void) => {
  const source = new EventSource(apiUrl(`${base}/${id}/stream`), { withCredentials: true });
  const on = <T,>(kind: string, handle: (data: T) => void) =>
    source.addEventListener(kind, (e) => {
      try {
        handle(JSON.parse((e as MessageEvent).data) as T);
      } catch {
        // a malformed event is skipped; the next task event repairs the view
      }
    });
  on<TaskView>('task', handlers.onTask);
  on<StepEvent>('step', handlers.onStep);
  on<Screenshot>('screenshot', handlers.onScreenshot);
  // The server ends the stream once the user is needed; EventSource reports
  // that as an error. Either way the hook decides whether to reconnect.
  source.onerror = () => {
    source.close();
    handlers.onError();
  };
  return () => source.close();
};

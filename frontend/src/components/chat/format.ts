import type { SeatMap, StepEvent } from '@/types/task';

const MAX_SUGGESTIONS = 4;

export const formatPrice = (price: unknown): string | null => {
  if (price === null || price === undefined || price === '') return null;
  if (typeof price === 'number') return `₹${price.toLocaleString('en-IN')}`;
  return String(price);
};

/** Side-by-side blocks of exactly ``count`` seats, a few per category. */
export const seatSuggestions = (map: SeatMap, count: number) =>
  map.categories.flatMap((category) => {
    const blocks: string[][] = [];
    for (const run of category.adjacent_runs) {
      for (let i = 0; i + count <= run.length && blocks.length < MAX_SUGGESTIONS; i += count) {
        blocks.push(run.slice(i, i + count));
      }
    }
    return blocks.map((seats) => ({ category: category.name, price: category.price, seats }));
  });

export type StepStatus = 'running' | 'done' | 'failed' | 'waiting' | 'recovering';

const STATUS_OF: Record<string, StepStatus> = {
  'workflow.task.started': 'running',
  'workflow.task.completed': 'done',
  'workflow.task.failed': 'failed',
  'workflow.needs_input': 'waiting',
  'workflow.step.recovery_attempted': 'recovering',
  'workflow.step.recovery_succeeded': 'done',
};

export const STATUS_TEXT: Record<StepStatus, string> = {
  running: 'running',
  done: 'done',
  failed: 'failed',
  waiting: 'waiting for you',
  recovering: 'recovering',
};

export const humanize = (step: string) => step.replace(/_/g, ' ');

/** Each step of one job with its latest status, in the order the steps started. */
export const stepRows = (events: StepEvent[]) => {
  const rows = new Map<string, { step: string; status: StepStatus; message: string | null }>();
  for (const e of events) {
    const status = STATUS_OF[e.event_type];
    if (!status || !e.step) continue;
    const row = rows.get(e.step);
    rows.set(e.step, { step: e.step, status, message: e.message ?? row?.message ?? null });
  }
  return [...rows.values()];
};

import React from 'react';
import { formatPrice } from '@/components/chat/format';
import type { TaskView } from '@/types/task';

type Row = { name?: unknown; price?: unknown; in_stock?: unknown; [k: string]: unknown };

/** A list of named, priced items in the result (e.g. the price check's matches). */
const pricedItems = (data: Record<string, unknown> | undefined): Row[] => {
  for (const value of Object.values(data ?? {})) {
    if (Array.isArray(value) && value.length > 0 && value.every((v) => v && typeof v === 'object' && 'name' in v && 'price' in v)) {
      return value as Row[];
    }
  }
  return [];
};

const TITLES: Partial<Record<TaskView['stage'], string>> = {
  DONE: 'Done',
  FAILED: 'It did not work',
  CANCELLED: 'Cancelled',
  UNSUPPORTED: 'Not supported yet',
};

/** The outcome of a finished task. */
export const ResultView: React.FC<{ task: TaskView }> = ({ task }) => {
  if (!task.final) return null;
  const data = task.result?.data;
  const items = pricedItems(data);
  const dryRun = task.job?.dry_run && task.commit_job_id && task.stage === 'DONE';
  return (
    <section className={`result result-${task.stage.toLowerCase()}`} aria-label="Result">
      <h2>{TITLES[task.stage] ?? task.stage}</h2>
      {dryRun && <p className="muted">This was a dry run: the agent stopped before contact details, and nothing was booked.</p>}
      {task.stage === 'FAILED' && task.errors.length > 1 && (
        <ul className="errors">
          {task.errors.slice(1).map((e, i) => (
            <li key={i}>{e}</li>
          ))}
        </ul>
      )}
      {items.length > 0 && (
        <table className="items">
          <thead>
            <tr>
              <th>Item</th>
              <th>Price</th>
              {'in_stock' in items[0] && <th>Stock</th>}
            </tr>
          </thead>
          <tbody>
            {items.map((item, i) => (
              <tr key={i}>
                <td>{String(item.name)}</td>
                <td>{formatPrice(item.price) ?? '-'}</td>
                {'in_stock' in items[0] && <td>{item.in_stock ? 'in stock' : 'out of stock'}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data && Object.keys(data).length > 0 && (
        <details>
          <summary>Details</summary>
          <pre>{JSON.stringify(data, null, 2)}</pre>
        </details>
      )}
    </section>
  );
};

import React, { useEffect, useRef, useState } from 'react';
import { formatPrice } from '@/components/chat/format';
import type { TaskView } from '@/types/task';

interface ApprovalDialogProps {
  task: TaskView;
  disabled: boolean;
  onApprove: () => void;
  onCancelTask: () => void;
  onClose: () => void;
}

/**
 * Shown when the commit job waits before an irreversible step. Approving
 * needs an explicit confirmation; closing the dialog decides nothing.
 */
export const ApprovalDialog: React.FC<ApprovalDialogProps> = ({ task, disabled, onApprove, onCancelTask, onClose }) => {
  const [understood, setUnderstood] = useState(false);
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);

  const chosenId = task.chosen?.option_id as string | undefined;
  const seats = (task.chosen?.choice as string[] | undefined) ?? [];
  const option = task.options.find((o) => o.option_id === chosenId);
  const step = task.job?.waiting_step ?? 'the next step';

  return (
    <div className="dialog-backdrop" onKeyDown={(e) => e.key === 'Escape' && onClose()}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="approval-title">
        <h2 id="approval-title">Approve the next step?</h2>
        <p>{task.question?.text || task.reply}</p>
        {option && (
          <dl className="summary">
            <dt>Show</dt>
            <dd>{[option.theatre ?? option.name, option.time, option.date].filter(Boolean).join(' · ')}</dd>
            {seats.length > 0 && (
              <>
                <dt>Seats</dt>
                <dd>{seats.join(', ')}</dd>
              </>
            )}
            {formatPrice(option.price) && (
              <>
                <dt>Listed price</dt>
                <dd>{formatPrice(option.price)}</dd>
              </>
            )}
          </dl>
        )}
        <p className="warning" role="note">
          The agent stopped before <strong>{step}</strong>. Once approved it continues past that step, and that cannot be undone.
        </p>
        <label className="check">
          <input ref={first} type="checkbox" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />
          I understand and want to continue.
        </label>
        <div className="dialog-actions">
          <button type="button" className="btn btn-primary" disabled={disabled || !understood} onClick={onApprove}>
            Approve
          </button>
          <button type="button" className="btn btn-outline" disabled={disabled} onClick={onCancelTask}>
            Cancel task
          </button>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Decide later
          </button>
        </div>
      </div>
    </div>
  );
};

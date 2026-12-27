import React, { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { tasksApi } from '@/api/tasks';
import { ApprovalDialog } from '@/components/chat/ApprovalDialog';
import { Composer } from '@/components/chat/Composer';
import { OptionCards } from '@/components/chat/OptionCards';
import { ResultView } from '@/components/chat/ResultView';
import { StepProgress } from '@/components/chat/StepProgress';
import { TraceView } from '@/components/chat/TraceView';
import { Transcript } from '@/components/chat/Transcript';
import { WatchPanel } from '@/components/chat/WatchPanel';
import { useTask } from '@/hooks/useTask';
import type { Stage } from '@/types/task';
import '@/styles/chat.css';

const STAGE_TEXT: Record<Stage, string> = {
  CLARIFYING: 'Needs your answer',
  WATCHING: 'Watching',
  EXPLORING: 'Looking up',
  AWAITING_INPUT: 'Needs your answer',
  CHOOSING: 'Choose an option',
  COMMITTING: 'Working on your choice',
  AWAITING_APPROVAL: 'Needs your approval',
  DONE: 'Done',
  FAILED: 'Failed',
  CANCELLED: 'Cancelled',
  UNSUPPORTED: 'Not supported',
};

const useExamples = () => {
  const [examples, setExamples] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    tasksApi
      .plugins()
      .then((plugins) => live && setExamples(plugins.flatMap((p) => p.examples.slice(0, 2))))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  return examples;
};

export const Chat: React.FC = () => {
  const { taskId = null } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const prefill = (location.state as { draft?: string } | null)?.draft ?? '';
  const t = useTask(taskId);
  const { task } = t;
  const examples = useExamples();
  const [draft, setDraft] = useState(prefill);
  const [dialogOpen, setDialogOpen] = useState(true);

  const awaitingApproval = task?.stage === 'AWAITING_APPROVAL' && task.actions.includes('approve');
  useEffect(() => {
    if (awaitingApproval) setDialogOpen(true);
  }, [awaitingApproval]);

  const startTask = async (message: string) => {
    const created = await t.start(message);
    if (created) navigate(`/tasks/${created.request_id}`);
  };

  const canAnswer = !!task && task.actions.includes('answer');
  const canCancel = !!task && task.actions.includes('cancel');

  return (
    <div className="chat-page">
      <div className="chat-main">
        <header className="chat-head">
          <h1>{task ? 'Task' : 'What should the agent do?'}</h1>
          {task && (
            <div className="chat-head-actions">
              <span className={`stage stage-${task.stage.toLowerCase()}`} data-testid="stage">
                {STAGE_TEXT[task.stage]}
              </span>
              {canCancel && (
                <button type="button" className="btn btn-outline" onClick={t.cancel} disabled={t.busy}>
                  {task.stage === 'WATCHING' ? 'Stop watching' : 'Cancel'}
                </button>
              )}
              <Link to="/" className="btn btn-ghost">
                New task
              </Link>
            </div>
          )}
        </header>

        {t.error && (
          <div className="banner banner-error" role="alert">
            <span>{t.error}</span>
            <button type="button" className="btn btn-ghost" onClick={t.clearError} aria-label="Dismiss">
              ×
            </button>
          </div>
        )}

        {!task && !taskId && (
          <div className="welcome">
            <p className="muted">
              Ask in plain words. The agent asks what it needs, looks things up in a browser, and shows you the options. Nothing
              that cannot be undone happens without your approval.
            </p>
            {examples.length > 0 && (
              <div className="examples" aria-label="Examples">
                {examples.map((e) => (
                  <button key={e} type="button" className="chip" onClick={() => setDraft(e)}>
                    {e}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {task && <Transcript task={task} onPick={t.answer} disabled={t.busy || !canAnswer} />}

        {task?.watch && task.stage === 'WATCHING' && <WatchPanel watch={task.watch} />}

        {task?.stage === 'CHOOSING' && task.actions.includes('choose') && (
          <OptionCards options={task.options} ticketCount={null} disabled={t.busy} onChoose={t.choose} />
        )}

        {awaitingApproval && !dialogOpen && (
          <button type="button" className="btn btn-primary" onClick={() => setDialogOpen(true)}>
            Review the approval
          </button>
        )}

        {task && <ResultView task={task} />}

        {(!taskId || canAnswer) && (
          <Composer
            label={task ? 'Your answer' : 'Your request'}
            placeholder={task ? 'Type your answer' : 'e.g. 2 tickets for a movie in Chennai tomorrow evening'}
            disabled={t.busy}
            initial={task ? '' : draft}
            onSend={task ? t.answer : startTask}
          />
        )}
      </div>

      {task && (task.explore_job_id || task.commit_job_id) && (
        <aside className="chat-side">
          <StepProgress task={task} steps={t.steps} screenshots={t.screenshots} />
          <TraceView key={task.request_id} taskId={task.request_id} />
        </aside>
      )}

      {task && awaitingApproval && dialogOpen && (
        <ApprovalDialog
          task={task}
          disabled={t.busy}
          onApprove={t.approve}
          onCancelTask={t.cancel}
          onClose={() => setDialogOpen(false)}
        />
      )}
    </div>
  );
};

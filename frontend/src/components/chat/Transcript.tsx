import React from 'react';
import type { Question, TaskView } from '@/types/task';

interface TranscriptProps {
  task: TaskView;
  onPick: (answer: string) => void;
  disabled: boolean;
}

/** The conversation so far, then the agent's current reply and any choices. */
export const Transcript: React.FC<TranscriptProps> = ({ task, onPick, disabled }) => {
  const lastAssistant = [...task.messages].reverse().find((m) => m.role === 'assistant');
  // The reply is shown as its own bubble unless the transcript already ends with it.
  const showReply = task.reply && task.reply !== lastAssistant?.text;
  const question: Question | null = task.actions.includes('answer') ? task.question : null;

  return (
    <ol className="transcript" aria-label="Conversation">
      {task.messages.map((m, i) => (
        <li key={i} className={`bubble bubble-${m.role}`}>
          {m.text}
        </li>
      ))}
      {showReply && (
        <li className="bubble bubble-assistant" data-testid="reply">
          {task.reply}
        </li>
      )}
      {question && question.choices.length > 0 && (
        <li className="choices" aria-label="Choices">
          {question.choices.map((c, i) => (
            <button
              key={c.value}
              type="button"
              className="chip"
              disabled={disabled}
              // The server reads a bare number as "choice number N".
              onClick={() => onPick(String(i + 1))}
            >
              {c.label}
            </button>
          ))}
        </li>
      )}
    </ol>
  );
};

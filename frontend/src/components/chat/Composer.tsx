import React, { useEffect, useState } from 'react';

interface ComposerProps {
  onSend: (text: string) => void;
  disabled: boolean;
  placeholder: string;
  label: string;
  initial?: string;
}

/** The message box: the first request, then the answers to the agent's questions. */
export const Composer: React.FC<ComposerProps> = ({ onSend, disabled, placeholder, label, initial = '' }) => {
  const [text, setText] = useState(initial);
  useEffect(() => setText(initial), [initial]);

  const send = (e: React.FormEvent) => {
    e.preventDefault();
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText('');
  };

  return (
    <form className="composer" onSubmit={send}>
      <label className="visually-hidden" htmlFor="composer-input">
        {label}
      </label>
      <input
        id="composer-input"
        type="text"
        value={text}
        maxLength={1000}
        placeholder={placeholder}
        onChange={(e) => setText(e.target.value)}
        disabled={disabled}
        autoComplete="off"
      />
      <button type="submit" className="btn btn-primary" disabled={disabled || !text.trim()}>
        Send
      </button>
    </form>
  );
};

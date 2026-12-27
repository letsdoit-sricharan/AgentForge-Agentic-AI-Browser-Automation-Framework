import React, { useEffect, useState } from 'react';
import { errorMessage } from '@/api/client';
import { fieldKind, preferencesApi, type PluginPreferences, type PreferenceField, type PreferenceValues } from '@/api/preferences';
import { PageContainer } from '@/components/common/PageContainer';
import '@/styles/chat.css';

type Draft = Record<string, string>;

const toDraft = (values: PreferenceValues): Draft =>
  Object.fromEntries(Object.entries(values).map(([k, v]) => [k, String(v)]));

/** Empty fields are left out (forgotten); numbers are sent as numbers. */
const toValues = (draft: Draft, properties: Record<string, PreferenceField>): PreferenceValues => {
  const values: PreferenceValues = {};
  for (const [name, raw] of Object.entries(draft)) {
    const text = raw.trim();
    if (!text) continue;
    const kind = fieldKind(properties[name] ?? {});
    values[name] = kind.type === 'number' || kind.type === 'integer' ? Number(text) : text;
  }
  return values;
};

const label = (name: string, field: PreferenceField) => field.title ?? name.replace(/_/g, ' ');

interface FormProps {
  entry: PluginPreferences;
  onSaved: (entry: PluginPreferences) => void;
}

const PreferenceForm: React.FC<FormProps> = ({ entry, onSaved }) => {
  const [draft, setDraft] = useState<Draft>(() => toDraft(entry.values));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const properties = entry.schema.properties ?? {};

  const run = async (action: () => Promise<PluginPreferences>) => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const next = await action();
      setDraft(toDraft(next.values));
      onSaved(next);
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="option"
      aria-label={`Preferences for ${entry.plugin}`}
      onSubmit={(e) => {
        e.preventDefault();
        void run(() => preferencesApi.save(entry.plugin, toValues(draft, properties)));
      }}
    >
      <header className="option-head">
        <h3>{entry.plugin}</h3>
      </header>
      <p className="muted">
        Used only when a request leaves them out; anything you say in a request wins. A saved theatre or language
        only puts those shows first.
      </p>
      {Object.entries(properties).map(([name, raw]) => {
        const field = fieldKind(raw);
        const id = `pref-${entry.plugin}-${name}`;
        const value = draft[name] ?? '';
        const set = (v: string) => setDraft((d) => ({ ...d, [name]: v }));
        return (
          <div key={name} className="field">
            <label htmlFor={id}>{label(name, field)}</label>
            {field.enum ? (
              <select id={id} value={value} onChange={(e) => set(e.target.value)} disabled={busy}>
                <option value="">No preference</option>
                {field.enum.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={id}
                type={field.type === 'number' || field.type === 'integer' ? 'number' : 'text'}
                value={value}
                min={field.type === 'number' ? 1 : undefined}
                max={field.maximum}
                maxLength={field.maxLength}
                onChange={(e) => set(e.target.value)}
                disabled={busy}
              />
            )}
            {field.description && <small className="muted">{field.description}</small>}
          </div>
        );
      })}
      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {saved && !error && (
        <p role="status" className="muted">
          {entry.summary ? `Saved: ${entry.summary}.` : 'Nothing saved.'}
        </p>
      )}
      <div className="option-tags">
        <button type="submit" className="btn btn-primary" disabled={busy}>
          Save
        </button>
        <button
          type="button"
          className="btn btn-outline"
          disabled={busy}
          onClick={() => void run(() => preferencesApi.clear(entry.plugin))}
        >
          Forget all
        </button>
      </div>
    </form>
  );
};

/** Saved preferences per plugin (GET /api/preferences). Chat can also change them: "remember my city is Chennai". */
export const Preferences: React.FC = () => {
  const [entries, setEntries] = useState<PluginPreferences[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    preferencesApi
      .list()
      .then((list) => live && setEntries(list))
      .catch((err) => live && setError(errorMessage(err)));
    return () => {
      live = false;
    };
  }, []);

  const replace = (next: PluginPreferences) =>
    setEntries((list) => (list ?? []).map((e) => (e.plugin === next.plugin ? next : e)));

  return (
    <PageContainer title="Preferences">
      <p className="muted">
        You can also tell the chat: “remember my city is Chennai”, “from now on I like the back rows”, or “forget my
        budget”.
      </p>
      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {!entries && !error && <p className="muted">Loading preferences...</p>}
      {entries && entries.length === 0 && <p className="muted">No installed plugin takes preferences.</p>}
      {entries?.map((entry) => <PreferenceForm key={entry.plugin} entry={entry} onSaved={replace} />)}
    </PageContainer>
  );
};

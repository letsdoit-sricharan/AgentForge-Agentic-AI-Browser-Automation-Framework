import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { errorMessage } from '@/api/client';
import { tasksApi } from '@/api/tasks';
import { PageContainer } from '@/components/common/PageContainer';
import type { PluginInfo } from '@/types/task';
import { ROUTES } from '@/utils/routes';
import '@/styles/chat.css';

/** The installed plugins, from their manifests (GET /api/plugins). */
export const Plugins: React.FC = () => {
  const [plugins, setPlugins] = useState<PluginInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();

  useEffect(() => {
    let live = true;
    tasksApi
      .plugins()
      .then((p) => live && setPlugins(p))
      .catch((err) => live && setError(errorMessage(err)));
    return () => {
      live = false;
    };
  }, []);

  return (
    <PageContainer title="Plugins">
      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {!plugins && !error && <p className="muted">Loading plugins...</p>}
      {plugins && plugins.length === 0 && <p className="muted">No plugins are installed.</p>}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: 'var(--spacing-md)' }}>
        {plugins?.map((p) => (
          <article key={p.id} className="option" aria-label={p.name}>
            <header className="option-head">
              <h3>{p.name}</h3>
              <span className="tag">v{p.version}</span>
            </header>
            <p>{p.description}</p>
            <ul className="steps">
              {p.workflows.map((w) => (
                <li key={w.name} className={`step ${w.read_only ? 'step-done' : 'step-waiting'}`}>
                  <span className="step-name">{w.name}</span>
                  <span className="step-status">
                    {w.read_only ? 'read-only' : `asks approval before: ${w.irreversible_steps.join(', ')}`}
                  </span>
                </li>
              ))}
            </ul>
            {p.examples.length > 0 && (
              <div className="examples" aria-label={`Examples for ${p.name}`}>
                {p.examples.map((e) => (
                  <button key={e} type="button" className="chip" onClick={() => navigate(ROUTES.HOME, { state: { draft: e } })}>
                    {e}
                  </button>
                ))}
              </div>
            )}
          </article>
        ))}
      </div>
    </PageContainer>
  );
};

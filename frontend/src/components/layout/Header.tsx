import React from 'react';
import { Link } from 'react-router-dom';
import { ROUTES } from '@/utils/routes';
import { useAuth } from '@/auth/context';
import { NotificationBell } from '@/components/layout/NotificationBell';

export const Header: React.FC = () => {
  const headerStyle: React.CSSProperties = {
    height: '56px',
    backgroundColor: 'var(--color-surface)',
    borderBottom: '1px solid var(--color-border)',
    display: 'flex',
    alignItems: 'center',
    padding: '0 var(--spacing-xl)',
    position: 'sticky',
    top: 0,
    zIndex: 10,
  };

  const auth = useAuth();

  return (
    <header style={headerStyle}>
      <Link to={ROUTES.HOME} style={{ fontWeight: 700, fontSize: '1.25rem', color: 'var(--color-primary)' }}>
        AgentForge
      </Link>
      {auth && (
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 'var(--spacing-md)', alignItems: 'center' }}>
          <NotificationBell />
          <span style={{ color: 'var(--color-text-secondary)' }}>{auth.user.name}</span>
          <button type="button" onClick={() => void auth.signOut()}>
            Sign out
          </button>
        </span>
      )}
    </header>
  );
};

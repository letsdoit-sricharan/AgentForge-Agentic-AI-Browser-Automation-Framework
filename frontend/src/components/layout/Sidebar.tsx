import React from 'react';
import { NavLink } from 'react-router-dom';
import { ROUTES } from '@/utils/routes';

export const Sidebar: React.FC = () => {
  const sidebarStyle: React.CSSProperties = {
    width: '200px',
    backgroundColor: 'var(--color-surface)',
    borderRight: '1px solid var(--color-border)',
    height: '100%',
    display: 'flex',
    flexDirection: 'column',
    padding: 'var(--spacing-lg) 0',
  };

  const linkStyle = (isActive: boolean): React.CSSProperties => ({
    padding: 'var(--spacing-md) var(--spacing-xl)',
    display: 'block',
    textDecoration: 'none',
    color: isActive ? 'var(--color-primary)' : 'var(--color-text)',
    backgroundColor: isActive ? 'var(--color-background)' : 'transparent',
    fontWeight: isActive ? 600 : 500,
    borderRight: isActive ? '3px solid var(--color-primary)' : '3px solid transparent',
  });

  return (
    <aside style={sidebarStyle}>
      <nav aria-label="Main">
        <NavLink to={ROUTES.HOME} end style={({ isActive }) => linkStyle(isActive)}>
          New task
        </NavLink>
        <NavLink to={ROUTES.PLUGINS} style={({ isActive }) => linkStyle(isActive)}>
          Plugins
        </NavLink>
        <NavLink to={ROUTES.PREFERENCES} style={({ isActive }) => linkStyle(isActive)}>
          Preferences
        </NavLink>
      </nav>
    </aside>
  );
};

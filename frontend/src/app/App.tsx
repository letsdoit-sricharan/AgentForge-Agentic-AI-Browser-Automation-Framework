import React from 'react';
import { RouterProvider } from 'react-router-dom';
import { router } from './routes';
import { ErrorBoundary } from '@/components/common/ErrorBoundary';
import { AuthGate } from '@/auth/AuthGate';

export const App: React.FC = () => {
  return (
    <ErrorBoundary>
      <AuthGate>
        <RouterProvider router={router} />
      </AuthGate>
    </ErrorBoundary>
  );
};

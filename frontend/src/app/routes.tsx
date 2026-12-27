import { createBrowserRouter } from 'react-router-dom';
import { ROUTES } from '@/utils/routes';
import { MainLayout } from '@/layouts/MainLayout';
import { Chat } from '@/pages/Chat';
import { Plugins } from '@/pages/Plugins';
import { Preferences } from '@/pages/Preferences';
import { NotFound } from '@/pages/NotFound';

export const routeConfig = [
  {
    path: ROUTES.HOME,
    element: <MainLayout />,
    children: [
      { index: true, element: <Chat /> },
      // A task keeps its own URL, so a reload (or a shared link) reopens it.
      { path: ROUTES.TASK, element: <Chat /> },
      { path: ROUTES.PLUGINS, element: <Plugins /> },
      { path: ROUTES.PREFERENCES, element: <Preferences /> },
      { path: ROUTES.NOT_FOUND, element: <NotFound /> },
    ],
  },
];

export const router = createBrowserRouter(routeConfig);

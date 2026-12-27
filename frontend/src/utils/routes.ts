export const ROUTES = {
  HOME: '/',
  TASK: '/tasks/:taskId',
  PLUGINS: '/plugins',
  PREFERENCES: '/preferences',
  NOT_FOUND: '*',
} as const;

export const taskPath = (id: string) => `/tasks/${id}`;

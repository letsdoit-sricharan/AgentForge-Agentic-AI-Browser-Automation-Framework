import { apiClient } from '@/api/client';

/** One in-app notification (M19), e.g. "Tickets are open". Kept on the server; nothing is sent out. */
export interface AppNotification {
  id: string;
  title: string;
  text: string;
  task_id: string | null;
  created_at: string;
  read: boolean;
}

export interface NotificationList {
  unread: number;
  items: AppNotification[];
}

const base = '/api/notifications';

export const notificationsApi = {
  list: async (): Promise<NotificationList> => (await apiClient.get(base)).data,

  markRead: async (id: string): Promise<void> => {
    await apiClient.post(`${base}/${encodeURIComponent(id)}/read`);
  },

  markAllRead: async (): Promise<void> => {
    await apiClient.post(`${base}/read-all`);
  },
};

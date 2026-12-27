import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { notificationsApi, type AppNotification } from '@/api/notifications';

export const POLL_MS = 30_000;

const browserNotifications = (): typeof Notification | null =>
  typeof window !== 'undefined' && 'Notification' in window ? window.Notification : null;

/**
 * The header's bell (M19): what the watches said ("Tickets are open"). It
 * asks the server every 30 seconds; while a tab is open and the user has
 * allowed it, a new one also shows as a browser notification. Nothing is
 * sent anywhere else.
 */
export const NotificationBell: React.FC = () => {
  const navigate = useNavigate();
  const [items, setItems] = useState<AppNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(false);
  const [permission, setPermission] = useState(() => browserNotifications()?.permission ?? 'denied');
  const seen = useRef<Set<string> | null>(null);

  const load = useCallback(async () => {
    try {
      const list = await notificationsApi.list();
      setItems(list.items);
      setUnread(list.unread);
      const Browser = browserNotifications();
      if (seen.current !== null && Browser?.permission === 'granted') {
        for (const n of list.items) {
          if (!n.read && !seen.current.has(n.id)) new Browser(n.title, { body: n.text, tag: n.id });
        }
      }
      // The first load only remembers: old notifications don't pop up again.
      seen.current = new Set([...(seen.current ?? []), ...list.items.map((n) => n.id)]);
    } catch {
      // Signed out or offline: the next poll tries again.
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const openOne = async (n: AppNotification) => {
    setOpen(false);
    if (!n.read) {
      setItems((prev) => prev.map((x) => (x.id === n.id ? { ...x, read: true } : x)));
      setUnread((u) => Math.max(0, u - 1));
      await notificationsApi.markRead(n.id).catch(() => undefined);
    }
    if (n.task_id) navigate(`/tasks/${n.task_id}`);
  };

  const readAll = async () => {
    setItems((prev) => prev.map((x) => ({ ...x, read: true })));
    setUnread(0);
    await notificationsApi.markAllRead().catch(() => undefined);
  };

  const allow = async () => {
    const Browser = browserNotifications();
    if (Browser) setPermission(await Browser.requestPermission());
  };

  return (
    <span style={{ position: 'relative' }}>
      <button
        type="button"
        className="btn btn-ghost"
        aria-label={unread ? `Notifications, ${unread} unread` : 'Notifications'}
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        🔔{unread > 0 && <span className="bell-count">{unread}</span>}
      </button>
      {open && (
        <div className="bell-panel" role="dialog" aria-label="Notifications">
          <div className="bell-head">
            <strong>Notifications</strong>
            {unread > 0 && (
              <button type="button" className="btn btn-ghost" onClick={() => void readAll()}>
                Mark all read
              </button>
            )}
          </div>
          {items.length === 0 ? (
            <p className="muted">Nothing yet. Ask me to tell you when tickets open.</p>
          ) : (
            <ul className="bell-list">
              {items.map((n) => (
                <li key={n.id}>
                  <button type="button" className={n.read ? 'bell-item' : 'bell-item bell-unread'} onClick={() => void openOne(n)}>
                    <strong>{n.title}</strong>
                    <span>{n.text}</span>
                    <small className="muted">{new Date(n.created_at).toLocaleString()}</small>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {permission === 'default' && (
            <button type="button" className="btn btn-outline" onClick={() => void allow()}>
              Also show browser notifications
            </button>
          )}
        </div>
      )}
    </span>
  );
};

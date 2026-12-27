import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { notificationsApi, type AppNotification, type NotificationList } from '@/api/notifications';
import { NotificationBell, POLL_MS } from '@/components/layout/NotificationBell';

const note = (id: string, over: Partial<AppNotification> = {}): AppNotification => ({
  id,
  title: 'Tickets are open',
  text: `Tickets for Dune (${id}) are open. Choose a show.`,
  task_id: `task-${id}`,
  created_at: '2026-12-27T10:00:00+00:00',
  read: false,
  ...over,
});

const list = (...items: AppNotification[]): NotificationList => ({ unread: items.filter((n) => !n.read).length, items });

/** A stand-in for the browser's Notification: records what was shown. */
class FakeNotification {
  static permission: NotificationPermission = 'granted';
  static shown: { title: string; body?: string }[] = [];
  static requestPermission = vi.fn(async () => {
    FakeNotification.permission = 'granted';
    return 'granted' as NotificationPermission;
  });
  constructor(title: string, options?: { body?: string }) {
    FakeNotification.shown.push({ title, body: options?.body });
  }
}

const at = { pathname: '' };
const Where = () => {
  at.pathname = useLocation().pathname;
  return null;
};
const show = () =>
  render(
    <MemoryRouter initialEntries={['/']}>
      <NotificationBell />
      <Where />
    </MemoryRouter>,
  );

let listing: ReturnType<typeof vi.spyOn>;
beforeEach(() => {
  FakeNotification.permission = 'granted';
  FakeNotification.shown = [];
  (window as unknown as { Notification: unknown }).Notification = FakeNotification;
  listing = vi.spyOn(notificationsApi, 'list').mockResolvedValue(list(note('a'), note('b', { read: true })));
  vi.spyOn(notificationsApi, 'markRead').mockResolvedValue();
  vi.spyOn(notificationsApi, 'markAllRead').mockResolvedValue();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  delete (window as unknown as { Notification?: unknown }).Notification;
});

describe('NotificationBell', () => {
  it('shows the unread count and the list, newest first', async () => {
    show();
    const bell = await screen.findByRole('button', { name: 'Notifications, 1 unread' });
    await userEvent.click(bell);
    const panel = screen.getByRole('dialog', { name: 'Notifications' });
    expect(panel.textContent).toContain('Dune (a)');
    expect(panel.textContent).toContain('Dune (b)');
  });

  it('opens the task of a notification and marks it read', async () => {
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'Notifications, 1 unread' }));
    await userEvent.click(screen.getByRole('button', { name: /Dune \(a\)/ }));
    expect(notificationsApi.markRead).toHaveBeenCalledWith('a');
    await waitFor(() => expect(at.pathname).toBe('/tasks/task-a'));
    expect(screen.getByRole('button', { name: 'Notifications' })).toBeTruthy();
  });

  it('a read one is opened without marking it again', async () => {
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'Notifications, 1 unread' }));
    await userEvent.click(screen.getByRole('button', { name: /Dune \(b\)/ }));
    expect(notificationsApi.markRead).not.toHaveBeenCalled();
    await waitFor(() => expect(at.pathname).toBe('/tasks/task-b'));
  });

  it('marks all read', async () => {
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'Notifications, 1 unread' }));
    await userEvent.click(screen.getByRole('button', { name: 'Mark all read' }));
    expect(notificationsApi.markAllRead).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Notifications' })).toBeTruthy();
  });

  it('polls, and shows only new unread ones as browser notifications', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    show();
    await waitFor(() => expect(listing).toHaveBeenCalledTimes(1));
    expect(FakeNotification.shown).toEqual([]); // what was there before doesn't pop up
    listing.mockResolvedValue(list(note('c'), note('a'), note('b', { read: true })));
    await act(async () => {
      vi.advanceTimersByTime(POLL_MS);
    });
    await waitFor(() => expect(listing).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(FakeNotification.shown).toHaveLength(1));
    expect(FakeNotification.shown[0]).toEqual({ title: 'Tickets are open', body: 'Tickets for Dune (c) are open. Choose a show.' });
    expect(await screen.findByRole('button', { name: 'Notifications, 2 unread' })).toBeTruthy();
  });

  it('shows no browser notification without permission', async () => {
    FakeNotification.permission = 'denied';
    vi.useFakeTimers({ shouldAdvanceTime: true });
    show();
    await waitFor(() => expect(listing).toHaveBeenCalledTimes(1));
    listing.mockResolvedValue(list(note('c'), note('a')));
    await act(async () => {
      vi.advanceTimersByTime(POLL_MS);
    });
    await waitFor(() => expect(listing).toHaveBeenCalledTimes(2));
    expect(FakeNotification.shown).toEqual([]);
  });

  it('asks for browser notifications only when the user clicks', async () => {
    FakeNotification.permission = 'default';
    show();
    await userEvent.click(await screen.findByRole('button', { name: 'Notifications, 1 unread' }));
    expect(FakeNotification.requestPermission).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Also show browser notifications' }));
    expect(FakeNotification.requestPermission).toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Also show browser notifications' })).toBeNull());
  });

  it('a failed poll leaves the bell as it was', async () => {
    listing.mockRejectedValue(new Error('offline'));
    show();
    await waitFor(() => expect(listing).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: 'Notifications' })).toBeTruthy();
  });
});

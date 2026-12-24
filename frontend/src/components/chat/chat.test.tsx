import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ApprovalDialog } from '@/components/chat/ApprovalDialog';
import { Composer } from '@/components/chat/Composer';
import { OptionCards } from '@/components/chat/OptionCards';
import { formatPrice, seatSuggestions, stepRows } from '@/components/chat/format';
import { ResultView } from '@/components/chat/ResultView';
import { StepProgress } from '@/components/chat/StepProgress';
import { Transcript } from '@/components/chat/Transcript';
import { OPTIONS, SEAT_MAP, awaitingApproval, committing, makeTask } from '@/test/fixtures';
import type { StepEvent } from '@/types/task';

const button = (name: string | RegExp) => screen.getByRole('button', { name });

describe('Transcript', () => {
  it('shows the conversation and does not repeat the reply it ends with', () => {
    render(<Transcript task={makeTask()} onPick={vi.fn()} disabled={false} />);
    const items = within(screen.getByRole('list', { name: 'Conversation' })).getAllByRole('listitem');
    expect(items.map((i) => i.textContent)).toEqual(['I want to watch Interstellar in Chennai', 'Which date?']);
  });

  it('shows a reply that is not in the transcript yet', () => {
    render(<Transcript task={makeTask({ stage: 'EXPLORING', reply: 'Looking that up...', actions: ['cancel'] })} onPick={vi.fn()} disabled={false} />);
    expect(screen.getByTestId('reply').textContent).toBe('Looking that up...');
  });

  it('sends a choice as its number, which the server reads as "choice N"', async () => {
    const onPick = vi.fn();
    const question = {
      slot: 'plugin',
      text: 'Which do you want?',
      choices: [
        { label: 'bookmyshow', value: 'bookmyshow' },
        { label: 'pricecheck', value: 'pricecheck' },
      ],
    };
    render(<Transcript task={makeTask({ question, reply: question.text })} onPick={onPick} disabled={false} />);
    await userEvent.click(button('pricecheck'));
    expect(onPick).toHaveBeenCalledWith('2');
  });

  it('offers no choices when answering is not an allowed action', () => {
    const question = { slot: 'x', text: 'Pick', choices: [{ label: 'A', value: 'a' }] };
    render(<Transcript task={makeTask({ question, actions: ['cancel'] })} onPick={vi.fn()} disabled={false} />);
    expect(screen.queryByRole('button', { name: 'A' })).toBeNull();
  });
});

describe('Composer', () => {
  it('sends the trimmed text and clears the box; blank text cannot be sent', async () => {
    const onSend = vi.fn();
    render(<Composer onSend={onSend} disabled={false} placeholder="p" label="Your answer" />);
    expect((button('Send') as HTMLButtonElement).disabled).toBe(true);
    const box = screen.getByLabelText('Your answer') as HTMLInputElement;
    await userEvent.type(box, '  tomorrow {enter}');
    expect(onSend).toHaveBeenCalledWith('tomorrow');
    expect(box.value).toBe('');
  });

  it('sends nothing while disabled', async () => {
    const onSend = vi.fn();
    render(<Composer onSend={onSend} disabled placeholder="p" label="Your answer" initial="hello" />);
    await userEvent.click(button('Send'));
    expect(onSend).not.toHaveBeenCalled();
  });
});

describe('OptionCards', () => {
  const open = async () => {
    const onChoose = vi.fn();
    render(<OptionCards options={OPTIONS} ticketCount={null} disabled={false} onChoose={onChoose} />);
    await userEvent.click(within(screen.getByRole('article', { name: /Starlight/ })).getByRole('button', { name: 'Choose seats' }));
    return onChoose;
  };

  it('formats prices: numbers in rupees, text as given, nothing when unknown', () => {
    expect(formatPrice(1250)).toBe('₹1,250');
    expect(formatPrice('₹180 onwards')).toBe('₹180 onwards');
    expect(formatPrice(null)).toBeNull();
    expect(formatPrice('')).toBeNull();
  });

  it('suggests blocks of exactly the ticket count from each side-by-side run', () => {
    expect(seatSuggestions(SEAT_MAP, 2).map((s) => s.seats)).toEqual([['L5', 'L6'], ['A1', 'A2']]);
    expect(seatSuggestions(SEAT_MAP, 3).map((s) => s.seats)).toEqual([['L5', 'L6', 'L7']]);
    expect(seatSuggestions(SEAT_MAP, 1).map((s) => s.seats)).toEqual([['L5'], ['L6'], ['L7'], ['A1'], ['A2']]);
  });

  it('shows each option with its price and tags; sold out and unexplored ones cannot be chosen', () => {
    render(<OptionCards options={OPTIONS} ticketCount={null} disabled={false} onChoose={vi.fn()} />);
    const star = screen.getByRole('article', { name: /Starlight/ });
    expect(star.textContent).toContain('₹250');
    expect(star.textContent).toContain('Matches your request');
    const soldOut = screen.getByRole('article', { name: /Regal Talkies 10:00 PM/ });
    expect(soldOut.textContent).toContain('Sold out');
    expect(within(soldOut).queryByRole('button')).toBeNull();
    const unexplored = screen.getByRole('article', { name: /Regal Talkies 04:00 PM/ });
    expect(unexplored.textContent).toContain('The seat map did not load.');
    expect(unexplored.textContent).toContain('₹180 onwards');
    expect(within(unexplored).queryByRole('button')).toBeNull();
  });

  it('chooses only exactly the ticket count, as a dry run by default', async () => {
    const onChoose = await open();
    const go = button('Try these seats (dry run)') as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    const seats = within(screen.getByRole('group', { name: 'Free seats' }));
    await userEvent.click(seats.getByRole('button', { name: 'L9' }));
    expect(go.disabled).toBe(true);
    await userEvent.click(seats.getByRole('button', { name: 'A1' }));
    // Two picked: every other seat is locked, and the choice can be sent.
    expect((seats.getByRole('button', { name: 'L5' }) as HTMLButtonElement).disabled).toBe(true);
    expect(go.disabled).toBe(false);
    await userEvent.click(go);
    expect(onChoose).toHaveBeenCalledWith('opt-star-1930', ['L9', 'A1'], true);
  });

  it('a suggestion picks its whole block; a picked seat can be dropped', async () => {
    const onChoose = await open();
    await userEvent.click(within(screen.getByRole('group', { name: 'Seats side by side' })).getByRole('button', { name: /A1, A2/ }));
    const seats = within(screen.getByRole('group', { name: 'Free seats' }));
    expect(seats.getByRole('button', { name: 'A1' }).getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(seats.getByRole('button', { name: 'A2' }));
    expect(seats.getByRole('button', { name: 'A2' }).getAttribute('aria-pressed')).toBe('false');
    await userEvent.click(seats.getByRole('button', { name: 'L5' }));
    await userEvent.click(button('Try these seats (dry run)'));
    expect(onChoose).toHaveBeenCalledWith('opt-star-1930', ['A1', 'L5'], true);
  });

  it('turning the dry run off warns that approval will be asked, and sends dry_run false', async () => {
    const onChoose = await open();
    expect(screen.queryByRole('note')).toBeNull();
    await userEvent.click(screen.getByRole('checkbox', { name: /Dry run/ }));
    expect(screen.getByRole('note').textContent).toContain('ask for your approval');
    await userEvent.click(within(screen.getByRole('group', { name: 'Seats side by side' })).getByRole('button', { name: /L5, L6/ }));
    await userEvent.click(button('Continue with these seats'));
    expect(onChoose).toHaveBeenCalledWith('opt-star-1930', ['L5', 'L6'], false);
  });
});

describe('ApprovalDialog', () => {
  const setup = () => {
    const props = { onApprove: vi.fn(), onCancelTask: vi.fn(), onClose: vi.fn() };
    render(<ApprovalDialog task={awaitingApproval()} disabled={false} {...props} />);
    return props;
  };

  it('shows what is being approved: the show, the seats and the step it stopped before', () => {
    setup();
    const dialog = screen.getByRole('dialog', { name: 'Approve the next step?' });
    expect(dialog.textContent).toContain('Starlight Cinemas · 07:30 PM · 2026-12-25');
    expect(dialog.textContent).toContain('L5, L6');
    expect(dialog.textContent).toContain('₹250');
    expect(within(dialog).getByRole('note').textContent).toContain('contact_details');
  });

  it('approves only after the explicit confirmation', async () => {
    const { onApprove } = setup();
    const approve = button('Approve') as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    await userEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('checkbox', { name: /I understand/ }));
    await userEvent.click(approve);
    expect(onApprove).toHaveBeenCalledTimes(1);
  });

  it('can cancel the task, or be closed without deciding (also with Escape)', async () => {
    const { onCancelTask, onClose, onApprove } = setup();
    await userEvent.click(button('Cancel task'));
    expect(onCancelTask).toHaveBeenCalledTimes(1);
    await userEvent.click(button('Decide later'));
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(2);
    expect(onApprove).not.toHaveBeenCalled();
  });
});

describe('StepProgress', () => {
  const ev = (job_id: string, step: string, event_type: string, message: string | null = null): StepEvent => ({
    job_id,
    step,
    event_type,
    timestamp: '2026-12-24T10:00:00',
    message,
  });

  it('keeps one row per step with its latest status, in start order', () => {
    const rows = stepRows([
      ev('j', 'open_home', 'workflow.task.started'),
      ev('j', 'open_home', 'workflow.task.completed'),
      ev('j', 'explore_workflow', 'workflow.started'), // not a step: ignored
      ev('j', 'choose_city', 'workflow.task.started'),
      ev('j', 'choose_city', 'workflow.task.failed', 'no city box'),
      ev('j', 'choose_city', 'workflow.step.recovery_attempted'),
      ev('j', 'collect_options', 'workflow.needs_input', 'Which theatre?'),
    ]);
    expect(rows.map((r) => [r.step, r.status])).toEqual([
      ['open_home', 'done'],
      ['choose_city', 'recovering'],
      ['collect_options', 'waiting'],
    ]);
    expect(rows.find((r) => r.step === 'choose_city')?.message).toBe('no city box');
  });

  it('groups steps and screenshots by job and shows the latest screenshot', () => {
    const steps = [ev('job-x', 'collect_options', 'workflow.task.completed'), ev('job-c', 'choose_seats', 'workflow.task.started')];
    const screenshots = [
      { job_id: 'job-x', index: 0, step: 'collect_options', url: '/api/tasks/task-1/screenshots/job-x/0' },
      { job_id: 'job-c', index: 0, step: 'choose_seats', url: '/api/tasks/task-1/screenshots/job-c/0' },
    ];
    render(<StepProgress task={committing()} steps={steps} screenshots={screenshots} />);
    const progress = screen.getByRole('region', { name: 'Progress' });
    expect(progress.textContent).toContain('Looking up');
    expect(progress.textContent).toContain('collect options');
    expect(progress.textContent).toContain('choose seats');
    expect(screen.getByRole('img', { name: 'Screenshot after collect options' }).getAttribute('src')).toBe(
      '/api/tasks/task-1/screenshots/job-x/0',
    );
    expect(screen.getByRole('img', { name: 'Latest screenshot: choose seats' })).toBeTruthy();
  });
});

describe('ResultView', () => {
  it('lists priced items from the result and the summary stage', () => {
    const task = makeTask({
      stage: 'DONE',
      final: true,
      plugin: 'pricecheck',
      actions: [],
      result: {
        success: true,
        message: 'Cheapest match: Cable at ₹349',
        data: {
          matches: [
            { name: 'FlexiMax Cable', price: 349, in_stock: true },
            { name: 'Other Cable', price: 499, in_stock: false },
          ],
        },
      },
    });
    render(<ResultView task={task} />);
    const rows = screen.getAllByRole('row').map((r) => r.textContent);
    expect(rows).toEqual(['ItemPriceStock', 'FlexiMax Cable₹349in stock', 'Other Cable₹499out of stock']);
    expect(screen.getByRole('heading').textContent).toBe('Done');
  });

  it('says a finished commit was a dry run and nothing was booked', () => {
    const base = committing();
    const task = { ...base, stage: 'DONE' as const, final: true, actions: [], job: { ...base.job!, dry_run: true } };
    render(<ResultView task={task} />);
    expect(screen.getByRole('region', { name: 'Result' }).textContent).toContain('nothing was booked');
  });

  it('shows nothing while the task is not final', () => {
    const { container } = render(<ResultView task={makeTask()} />);
    expect(container.innerHTML).toBe('');
  });
});

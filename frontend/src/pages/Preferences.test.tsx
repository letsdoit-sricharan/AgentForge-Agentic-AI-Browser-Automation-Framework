import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosHeaders } from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { fieldKind, preferencesApi, type PluginPreferences } from '@/api/preferences';
import { Preferences } from '@/pages/Preferences';
import { OptionCards } from '@/components/chat/OptionCards';

const SCHEMA = {
  properties: {
    city: { anyOf: [{ type: 'string', maxLength: 60 }, { type: 'null' }], title: 'City', description: 'Home city.' },
    seat_preference: { anyOf: [{ enum: ['front', 'middle', 'back'], type: 'string' }, { type: 'null' }], title: 'Seat Preference' },
    max_price: { anyOf: [{ type: 'number', maximum: 10000 }, { type: 'null' }], title: 'Max Price' },
    language: { anyOf: [{ enum: ['English', 'Hindi'], type: 'string' }, { type: 'null' }], title: 'Language' },
  },
};

const entry = (values: PluginPreferences['values'] = {}, summary = ''): PluginPreferences => ({
  plugin: 'bookmyshow',
  schema: SCHEMA,
  values,
  summary,
});

const show = () =>
  render(
    <MemoryRouter>
      <Preferences />
    </MemoryRouter>,
  );

beforeEach(() => {
  vi.spyOn(preferencesApi, 'list').mockResolvedValue([entry({ city: 'Chennai', max_price: 300 }, 'city Chennai')]);
});
afterEach(() => vi.restoreAllMocks());

describe('Preferences', () => {
  it('builds the form from the schema and shows what is saved', async () => {
    show();
    const form = await screen.findByRole('form', { name: 'Preferences for bookmyshow' });
    expect(within(form).getByLabelText('City')).toHaveProperty('value', 'Chennai');
    expect(within(form).getByLabelText('Max Price')).toHaveProperty('value', '300');
    expect(within(form).getByLabelText('Max Price')).toHaveProperty('type', 'number');
    const seats = within(form).getByLabelText('Seat Preference') as HTMLSelectElement;
    expect([...seats.options].map((o) => o.value)).toEqual(['', 'front', 'middle', 'back']);
    expect(seats.value).toBe('');
  });

  it('saves the fields that are filled in, numbers as numbers, and leaves out empty ones', async () => {
    const save = vi
      .spyOn(preferencesApi, 'save')
      .mockResolvedValue(entry({ seat_preference: 'back', max_price: 250, language: 'Hindi' }, 'seats at the back'));
    const user = userEvent.setup();
    show();
    const form = await screen.findByRole('form', { name: 'Preferences for bookmyshow' });
    await user.clear(within(form).getByLabelText('City'));
    await user.clear(within(form).getByLabelText('Max Price'));
    await user.type(within(form).getByLabelText('Max Price'), '250');
    await user.selectOptions(within(form).getByLabelText('Seat Preference'), 'back');
    await user.selectOptions(within(form).getByLabelText('Language'), 'Hindi');
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect(save).toHaveBeenCalledWith('bookmyshow', { max_price: 250, seat_preference: 'back', language: 'Hindi' });
    expect(await within(form).findByRole('status')).toHaveProperty('textContent', 'Saved: seats at the back.');
  });

  it('shows why the server refused a value', async () => {
    vi.spyOn(preferencesApi, 'save').mockRejectedValue(
      new AxiosError('failed', '422', undefined, undefined, {
        status: 422,
        statusText: '',
        data: { detail: [{ msg: 'Input should be less than or equal to 10000' }] },
        headers: {},
        config: { headers: new AxiosHeaders() },
      }),
    );
    const user = userEvent.setup();
    show();
    const form = await screen.findByRole('form', { name: 'Preferences for bookmyshow' });
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect((await within(form).findByRole('alert')).textContent).toBe('Input should be less than or equal to 10000');
  });

  it('forgets everything', async () => {
    const clear = vi.spyOn(preferencesApi, 'clear').mockResolvedValue(entry());
    const user = userEvent.setup();
    show();
    const form = await screen.findByRole('form', { name: 'Preferences for bookmyshow' });
    await user.click(within(form).getByRole('button', { name: 'Forget all' }));
    expect(clear).toHaveBeenCalledWith('bookmyshow');
    await waitFor(() => expect(within(form).getByLabelText('City')).toHaveProperty('value', ''));
    expect(within(form).getByRole('status').textContent).toBe('Nothing saved.');
  });

  it('says so when no plugin takes preferences', async () => {
    vi.spyOn(preferencesApi, 'list').mockResolvedValueOnce([]);
    show();
    expect(await screen.findByText('No installed plugin takes preferences.')).toBeTruthy();
  });
});

describe('fieldKind', () => {
  it('unwraps an optional field', () => {
    expect(fieldKind(SCHEMA.properties.language).enum).toEqual(['English', 'Hindi']);
    expect(fieldKind({ type: 'string' })).toEqual({ type: 'string' });
  });
});

describe('option cards', () => {
  it('show the language and format of a show', () => {
    render(
      <OptionCards
        options={[{ option_id: 'o1', theatre: 'Regal Screens', time: '06:45 PM', language: 'Hindi', format: '2D' }]}
        ticketCount={2}
        disabled={false}
        onChoose={() => undefined}
      />,
    );
    expect(screen.getByText('06:45 PM · Hindi 2D')).toBeTruthy();
  });
});

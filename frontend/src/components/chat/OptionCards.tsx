import React, { useMemo, useState } from 'react';
import { formatPrice, seatSuggestions } from '@/components/chat/format';
import type { SeatMap, TaskOption } from '@/types/task';

interface SeatPickerProps {
  map: SeatMap;
  count: number;
  selected: string[];
  onChange: (seats: string[]) => void;
}

const SeatPicker: React.FC<SeatPickerProps> = ({ map, count, selected, onChange }) => {
  const suggestions = useMemo(() => seatSuggestions(map, count), [map, count]);
  const toggle = (seat: string) => {
    if (selected.includes(seat)) onChange(selected.filter((s) => s !== seat));
    else if (selected.length < count) onChange([...selected, seat]);
  };

  return (
    <div className="seat-picker">
      <p className="muted">
        Pick exactly {count} seat{count === 1 ? '' : 's'}. Only seats that were free when the agent looked are shown;
        they are checked again before anything is clicked.
      </p>
      {map.categories.length > 0 && (
        <ul className="categories" aria-label="Seat categories">
          {map.categories.map((c) => (
            <li key={c.name}>
              <strong>{c.name}</strong> {formatPrice(c.price) ?? 'price not shown'} · {c.free} of {c.total} free
            </li>
          ))}
        </ul>
      )}
      {suggestions.length > 0 && (
        <div className="suggestions" role="group" aria-label="Seats side by side">
          {suggestions.map((s) => {
            const key = s.seats.join(',');
            const active = selected.join(',') === key;
            return (
              <button
                key={`${s.category}-${key}`}
                type="button"
                className={`chip${active ? ' chip-active' : ''}`}
                aria-pressed={active}
                onClick={() => onChange(s.seats)}
              >
                {s.seats.join(', ')} · {s.category}
                {formatPrice(s.price) ? ` ${formatPrice(s.price)}` : ''}
              </button>
            );
          })}
        </div>
      )}
      <div className="seats" role="group" aria-label="Free seats">
        {map.free_seats.map((seat) => {
          const active = selected.includes(seat);
          return (
            <button
              key={seat}
              type="button"
              className={`seat${active ? ' seat-active' : ''}`}
              aria-pressed={active}
              disabled={!active && selected.length >= count}
              onClick={() => toggle(seat)}
            >
              {seat}
            </button>
          );
        })}
      </div>
    </div>
  );
};

interface OptionCardsProps {
  options: TaskOption[];
  ticketCount: number | null;
  disabled: boolean;
  onChoose: (optionId: string, seats: string[], dryRun: boolean) => void;
}

/** The explored options; one can be opened to pick its seats and start the commit. */
export const OptionCards: React.FC<OptionCardsProps> = ({ options, ticketCount, disabled, onChoose }) => {
  const [openId, setOpenId] = useState<string | null>(null);
  const [seats, setSeats] = useState<string[]>([]);
  const [dryRun, setDryRun] = useState(true);

  const open = (id: string) => {
    setOpenId(id === openId ? null : id);
    setSeats([]);
  };

  return (
    <div className="options" aria-label="Options">
      {options.map((o) => {
        const title = o.theatre ?? o.name ?? o.option_id;
        const price = formatPrice(o.price);
        const map = o.seat_map ?? null;
        const count = map?.ticket_count ?? ticketCount ?? 1;
        const isOpen = openId === o.option_id;
        const soldOut = o.available === false;
        return (
          <article key={o.option_id} className={`option${isOpen ? ' option-open' : ''}`} aria-label={`${title} ${o.time ?? ''}`.trim()}>
            <header className="option-head">
              <div>
                <h3>{title}</h3>
                <div className="muted">
                  {[o.time, o.date, [o.language, o.format].filter(Boolean).join(' ')].filter(Boolean).join(' · ')}
                </div>
              </div>
              <div className="option-tags">
                {price && <span className="tag">{price}</span>}
                {o.matches_request && <span className="tag tag-good">Matches your request</span>}
                {soldOut && <span className="tag tag-bad">Sold out</span>}
              </div>
            </header>
            {map ? (
              !soldOut && (
                <button type="button" className="btn btn-outline" onClick={() => open(o.option_id)} disabled={disabled}>
                  {isOpen ? 'Hide seats' : 'Choose seats'}
                </button>
              )
            ) : (
              <p className="muted">{o.seat_map_error ?? 'The seat map of this show was not explored, so it cannot be chosen.'}</p>
            )}
            {isOpen && map && (
              <div className="option-body">
                <SeatPicker map={map} count={count} selected={seats} onChange={setSeats} />
                <label className="check">
                  <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
                  Dry run: stop before contact details. Nothing is booked.
                </label>
                {!dryRun && (
                  <p className="warning" role="note">
                    Not a dry run. The agent will stop and ask for your approval before the first step that cannot be undone.
                  </p>
                )}
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={disabled || seats.length !== count}
                  onClick={() => onChoose(o.option_id, seats, dryRun)}
                >
                  {dryRun ? 'Try these seats (dry run)' : 'Continue with these seats'}
                </button>
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
};

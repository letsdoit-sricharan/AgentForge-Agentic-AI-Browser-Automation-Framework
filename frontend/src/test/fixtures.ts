import type { TaskOption, TaskView } from '@/types/task';

export const SEAT_MAP = {
  seat_layout_url: 'http://fixture/seats/1',
  ticket_count: 2,
  categories: [
    { name: 'EXECUTIVE', price: 250, total: 10, free: 5, adjacent_runs: [['L5', 'L6', 'L7']] },
    { name: 'RECLINER', price: 600, total: 4, free: 2, adjacent_runs: [['A1', 'A2']] },
  ],
  free_seats: ['L5', 'L6', 'L7', 'L9', 'A1', 'A2'],
};

export const OPTIONS: TaskOption[] = [
  {
    option_id: 'opt-star-1930',
    date: '2026-12-25',
    theatre: 'Starlight Cinemas',
    time: '07:30 PM',
    available: true,
    price: 250,
    matches_request: true,
    seat_map: SEAT_MAP,
    seat_map_error: null,
  },
  {
    option_id: 'opt-rgal-2200',
    date: '2026-12-25',
    theatre: 'Regal Talkies',
    time: '10:00 PM',
    available: false,
    price: null,
    matches_request: false,
    seat_map: null,
    seat_map_error: null,
  },
  {
    option_id: 'opt-rgal-1600',
    date: '2026-12-25',
    theatre: 'Regal Talkies',
    time: '04:00 PM',
    available: true,
    price: '₹180 onwards',
    matches_request: false,
    seat_map: null,
    seat_map_error: 'The seat map did not load.',
  },
];

export const makeTask = (over: Partial<TaskView> = {}): TaskView => ({
  request_id: 'task-1',
  stage: 'CLARIFYING',
  final: false,
  plugin: 'bookmyshow',
  workflow: 'explore_workflow',
  state: null,
  job: null,
  explore_job_id: null,
  commit_job_id: null,
  reply: 'Which date?',
  question: { slot: 'show_date', text: 'Which date?', choices: [] },
  options: [],
  chosen: null,
  draft: {},
  result: null,
  errors: [],
  actions: ['answer', 'cancel'],
  messages: [
    { role: 'user', text: 'I want to watch Interstellar in Chennai' },
    { role: 'assistant', text: 'Which date?' },
  ],
  created_at: '2026-12-24T10:00:00',
  updated_at: '2026-12-24T10:00:00',
  ...over,
});

const job = (id: string, workflow: string, state: string, extra: Partial<NonNullable<TaskView['job']>> = {}) => ({
  id,
  workflow,
  state,
  dry_run: true,
  approved: false,
  cancel_requested: false,
  current_step: null,
  next_step: null,
  waiting_step: null,
  ...extra,
});

export const exploring = (over: Partial<TaskView> = {}) =>
  makeTask({
    stage: 'EXPLORING',
    state: 'RUNNING',
    job: job('job-x', 'explore_workflow', 'RUNNING'),
    explore_job_id: 'job-x',
    reply: 'Looking that up...',
    question: null,
    actions: ['cancel'],
    ...over,
  });

export const choosing = (over: Partial<TaskView> = {}) =>
  makeTask({
    stage: 'CHOOSING',
    state: 'COMPLETED',
    job: job('job-x', 'explore_workflow', 'COMPLETED'),
    explore_job_id: 'job-x',
    reply: 'I found 3 option(s). Which one would you like?',
    question: null,
    options: OPTIONS,
    actions: ['choose', 'cancel'],
    ...over,
  });

export const committing = (over: Partial<TaskView> = {}) =>
  makeTask({
    stage: 'COMMITTING',
    state: 'RUNNING',
    job: job('job-c', 'commit_workflow', 'RUNNING', { dry_run: false }),
    explore_job_id: 'job-x',
    commit_job_id: 'job-c',
    reply: 'Working on your choice...',
    question: null,
    options: OPTIONS,
    chosen: { option_id: 'opt-star-1930', choice: ['L5', 'L6'], dry_run: false },
    actions: ['approve', 'cancel'],
    ...over,
  });

export const awaitingApproval = (over: Partial<TaskView> = {}) =>
  committing({
    stage: 'AWAITING_APPROVAL',
    state: 'AWAITING_APPROVAL',
    job: job('job-c', 'commit_workflow', 'AWAITING_APPROVAL', { dry_run: false, waiting_step: 'contact_details' }),
    reply: "Step 'contact_details' cannot be undone. Approve to continue.",
    question: { slot: 'approval', text: "Step 'contact_details' cannot be undone. Approve to continue.", choices: [] },
    actions: ['approve', 'cancel'],
    ...over,
  });

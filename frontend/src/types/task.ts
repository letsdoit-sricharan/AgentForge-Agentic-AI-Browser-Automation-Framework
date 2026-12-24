// The conversation API (backend/app/api/endpoints/tasks.py, M12).

export type Stage =
  | 'CLARIFYING'
  | 'EXPLORING'
  | 'AWAITING_INPUT'
  | 'CHOOSING'
  | 'COMMITTING'
  | 'AWAITING_APPROVAL'
  | 'DONE'
  | 'FAILED'
  | 'CANCELLED'
  | 'UNSUPPORTED';

export type Action = 'answer' | 'choose' | 'approve' | 'cancel';

export const WORKING_STAGES: readonly Stage[] = ['EXPLORING', 'COMMITTING'];

export interface Choice {
  label: string;
  value: string;
}

export interface Question {
  slot: string | null;
  text: string;
  choices: Choice[];
}

export interface Message {
  role: 'user' | 'assistant';
  text: string;
}

export interface JobSummary {
  id: string;
  workflow: string;
  state: string;
  dry_run: boolean;
  approved: boolean;
  cancel_requested: boolean;
  current_step: string | null;
  next_step: number | null;
  waiting_step: string | null;
}

export interface SeatCategory {
  name: string;
  price: number | null;
  total: number;
  free: number;
  adjacent_runs: string[][];
}

export interface SeatMap {
  seat_layout_url: string | null;
  ticket_count: number | null;
  categories: SeatCategory[];
  free_seats: string[];
}

// Options are defined by each plugin; these are the fields the cards know.
export interface TaskOption {
  option_id: string;
  theatre?: string;
  name?: string;
  time?: string;
  date?: string | null;
  available?: boolean | null;
  price?: number | string | null;
  matches_request?: boolean;
  seat_map?: SeatMap | null;
  seat_map_error?: string | null;
  [key: string]: unknown;
}

export interface JobResult {
  success?: boolean;
  message?: string;
  data?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface TaskView {
  request_id: string;
  stage: Stage;
  final: boolean;
  plugin: string | null;
  workflow: string | null;
  state: string | null;
  job: JobSummary | null;
  explore_job_id: string | null;
  commit_job_id: string | null;
  reply: string;
  question: Question | null;
  options: TaskOption[];
  chosen: Record<string, unknown> | null;
  draft: Record<string, unknown> | null;
  result: JobResult | null;
  errors: string[];
  actions: Action[];
  messages: Message[];
  created_at: string | null;
  updated_at: string | null;
}

export interface StepEvent {
  job_id: string;
  step: string;
  event_type: string;
  timestamp: string;
  message: string | null;
}

export interface Screenshot {
  job_id: string;
  index: number;
  step: string;
  url: string;
}

export interface WorkflowInfo {
  name: string;
  description: string;
  irreversible_steps: string[];
  read_only: boolean;
}

export interface PluginInfo {
  id: string;
  name: string;
  description: string;
  version: string;
  enabled: boolean;
  default_workflow: string;
  workflows: WorkflowInfo[];
  keywords: string[];
  examples: string[];
  conversational: boolean;
  commit_workflow: string | null;
}

export interface UserSummary {
  id: number;
  username: string;
  email: string;
  first_name?: string;
  last_name?: string;
  experience_notes?: string;
}

export interface Shift {
  id: number;
  event: number;
  title: string;
  date: string;
  start_time: string;
  end_time: string;
  capacity: number | null;
  is_critical: boolean;
  // True when the viewer leads any oppgave on this vakt.
  is_led_by_viewer: boolean;
}

export interface OppgaveSlot {
  id: number;
  shift: number;
  shift_title: string;
  skill_name: string;
  is_flexible: boolean;
  capacity: number | null;
  signup_count: number;
  assigned_count: number;
  is_full: boolean;
  is_led_by_viewer: boolean;
}

// One of the viewer's own signups or assignments (see /my-schedule/).
export interface ScheduleEntry {
  slot: number;
  shift: number;
  shift_title: string;
  date: string;
  start_time: string;
  end_time: string;
  skill_name: string;
  is_flexible: boolean;
}

export interface Schedule {
  date: string;
  // The vakt a check-in is for right now, and when it was done (attendance is
  // per vakt).
  current_shift: { id: number; title: string } | null;
  checked_in_at: string | null;
  signups: ScheduleEntry[];
  assignments: ScheduleEntry[];
}

export type CheckinMode = "personal_qr" | "event_qr";

export interface AppEvent {
  id: number;
  title: string;
  description?: string;
  date?: string;
  code?: string;
  is_active?: boolean;
  checkin_mode?: CheckinMode;
  viewer_role?: string | null;
}

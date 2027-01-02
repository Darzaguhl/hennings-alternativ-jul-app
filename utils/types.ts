export interface UserSummary {
  id: number;
  username: string;
  email: string;
  first_name?: string;
  last_name?: string;
  experience_notes?: string;
  photo?: string | null;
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
  // Only on signups: 1, 2 or 3 in the order they were picked; null for «Hva som helst», the fallback.
  choice?: number | null;
  // Only on signups: whether an organiser has said yes to this vakt yet. A denied signup is taken away.
  approval?: "waiting" | "approved";
  // Only on assignments: at their station («på plass»). True from checking in
  // unless the event asks for a check-in at the station too.
  on_station?: boolean;
  // Only on assignments, which are only listed once checked in: who leads this oppgave on this vakt (names only).
  leaders?: string[];
  // The same people, with a picture if they have one.
  leader_cards?: { name: string; photo: string | null }[];
  meal_start?: string | null;
  meal_end?: string | null;
  meal_note?: string;
  // Only on assignments: how to do the oppgave, and the colour of its name tag.
  instructions?: string;
  color?: string;
}

// «Julene dine» (see /users/me/history/).
export interface WorkDone {
  days: number;
  // Going by the vaktplan.
  hours: number;
  oppgaver: { name: string; count: number }[];
}

export interface History {
  totals: WorkDone & { vakter: number; juler: number; tasks_done: number; drive_stops: number };
  years: (WorkDone & {
    year: string;
    vakter: { shift_title: string; date: string; start_time: string | null; end_time: string | null; oppgave: string | null }[];
  })[];
  achievements_on: boolean;
  // `rare`: the hard one, shown apart.
  achievements: {
    key: string;
    title: string;
    description: string;
    goal: number;
    progress: number;
    earned_on: string | null;
    rare: boolean;
  }[];
}

// Where they were told they are placed, when the plan was published. Not the live plan, which is a draft
// until then; and not who leads it, which they hear when they check in.
export interface PlannedEntry {
  shift: number;
  shift_title: string;
  date: string;
  start_time: string;
  end_time: string;
  skill_name: string;
  color: string;
  // When check-in opens, and closes (null: not until the vakt is over).
  checkin_opens: string;
  checkin_closes: string | null;
  meal_start?: string | null;
  meal_end?: string | null;
  meal_note?: string;
  instructions?: string;
}

// What one has written about a placement. `read` once the planners have dealt with it.
export interface OwnFeedback {
  id: number;
  shift: number;
  at: string;
  message: string;
  read: boolean;
  reply: { text: string; at: string } | null;
}

export interface Schedule {
  feedback?: OwnFeedback[];
  date: string;
  // Practical information every volunteer should know, one point per line.
  volunteer_info?: string;
  // Whether there is a map of the house this person may see, and where the film for volunteers is.
  map?: boolean;
  video_url?: string;
  // The vakt a check-in is for right now, and when it was done (attendance is
  // per vakt).
  current_shift: { id: number; title: string } | null;
  checked_in_at: string | null;
  signups: ScheduleEntry[];
  assignments: ScheduleEntry[];
  // Published placements on vakter still to come that they haven't checked in to.
  planned?: PlannedEntry[];
  // The event asks volunteers to say themselves when they are at their station.
  station_checkin?: boolean;
  // How many have signed up for each vakt (and how many it takes), or null when the event doesn't show it.
  vakt_counts?: Record<string, { signed_up: number; needed: number | null }> | null;
  // Whether the numbers are everyone who asked or only the approved.
  vakt_counts_mode?: "requests" | "approved";
  // The same per oppgave slot, or null when the event doesn't show it.
  oppgave_counts?: Record<string, number> | null;
  // Leaving a vakt is a request with a message, which the organisers answer.
  cancel_needs_approval?: boolean;
  cancel_requests?: Record<string, { message: string; at: string }>;
}


export interface AppEvent {
  id: number;
  title: string;
  description?: string;
  date?: string;
  is_active?: boolean;
  viewer_role?: string | null;
}

// «Hendelser»: what the leaders tell each other during a vakt. The same list as on Live in the dashboard.
export interface LogEntry {
  key: string;
  id: number;
  type: "incident" | "help";
  kind: string;
  urgent: boolean;
  /** The oppgave it is about; empty for the vakt as a whole. */
  name: string;
  text: string;
  by: string;
  vakt: string;
  shift: number;
  created_at: string;
  closed_at: string | null;
  closed_by: string;
  resolution: string;
  can_close: boolean;
  // Help requests only.
  needed?: number;
}

export interface LivePerson {
  id: number;
  name: string;
  photo: string | null;
  arrived: boolean;
  on_station: boolean;
  /** Set while they are on pause: the request to end when they are back. */
  pause_id: number | null;
}

export interface LiveStation {
  id: number;
  name: string;
  color: string;
  min: number | null;
  priority: "critical" | "important" | "reducible";
  rank: number;
  /** How many it is short of its minimum, counting those who are there now. */
  short: number;
  leaders: string[];
  mine: boolean;
  /** A «Hent hjelp» request is open for it. */
  asking: boolean;
  planned: number;
  arrived: number;
  on_station: number;
  /** How many are on pause, and so not counted as «på plass». */
  resting: number;
  /** Only for staff, and for a leader's own oppgaver. */
  people?: LivePerson[];
}

/** «Hent hjelp»: a leader has asked for more people on an oppgave. */
export interface HelpAsk {
  id: number;
  name: string;
  needed: number;
  sent: number;
  left: number;
  note: string;
  by: string;
  /** The viewer leads the oppgave that asked. */
  mine: boolean;
  suggestions: {
    waiting: number;
    stations: { id: number; name: string; spare: number; below_minimum: boolean }[];
  };
}

/** «Pause», «Bytte oppgave» or «Bytte plass», waiting for an answer from the viewer. */
export interface FloorAsk {
  id: number;
  kind: "pause" | "swap" | "rotate";
  /** «mate»: waiting for the one they want to change spot with. */
  status: "mate" | "waiting" | "later";
  /** That person's name, for a change of spot. */
  mate: string;
  name: string;
  photo: string | null;
  slot: number;
  to_slot: number | null;
  note: string;
  /** They are in their oppgave's «på plass» now. */
  counted: boolean;
  /** The viewer may answer it: an oppgave they lead, or they run every oppgave. */
  can_answer: boolean;
}

/** The viewer's own oppgave on a vakt running now, and where their request stands. */
export interface FloorVakt {
  shift: number;
  slot: number;
  skill_name: string;
  leaders: string[];
  moved: boolean;
  targets: { slot: number; name: string }[];
  /** The posts on the house map for this oppgave. */
  spots: string[];
  /** The others on the oppgave who are there. */
  teammates: { id: number; name: string }[];
  /** Someone asking to change spot with the viewer. */
  with_me: { id: number; status: "mate" | "waiting" | "later" | "approved"; name: string; spot: string } | null;
  request: {
    id: number;
    kind: "pause" | "swap" | "rotate";
    status: "mate" | "waiting" | "later" | "approved" | "denied";
    by_leader: boolean;
    mate_name: string;
    mate_said_no: boolean;
    /** The reason for a swap, or the spot they would rather stand on. */
    note: string;
    to_name: string;
    back_by: string | null;
  } | null;
}

export interface LiveVakt {
  shift: { id: number; title: string; date: string; start_time: string; end_time: string };
  standing: { level: "ok" | "short" | "critical"; short: number; short_critical: number };
  help: HelpAsk[];
  requests: FloorAsk[];
  /** The viewer may act on every oppgave (eier, admin, koordinator); otherwise only on those they lead. */
  staff: boolean;
  /** The viewer is shown everyone, also where they can't act (a leder). */
  sees_all: boolean;
  unplaced_arrived: { id: number; name: string; photo: string | null }[];
  stations: LiveStation[];
}

/** The part of the live view the app uses. */
export interface LiveLog {
  running: LiveVakt[];
  log: LogEntry[];
  incident_kinds: { value: string; label: string }[];
}

// «Beskjeder»: what has been sent to the volunteer, newest first.
export interface Message {
  id: number;
  title: string;
  body: string;
  kind: string;
  created_at: string;
  unread: boolean;
}

export interface Messages {
  unread: number;
  messages: Message[];
}

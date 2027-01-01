import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useAuth } from "./AuthContext";
import type { AppEvent, Shift } from "./types";

interface EventState {
  /** The active event, which is what the app is about. */
  event: AppEvent | null;
  shifts: Shift[];
  loading: boolean;
  error: string | null;
  /** Runs check-in (admins included). */
  isStaff: boolean;
  runsOppgaver: boolean;
  /** Leads at least one oppgave. */
  isLeader: boolean;
  /** Reports and reads hendelser: check-in staff, ledere and oppgave leaders. */
  seesHendelser: boolean;
  reload: () => Promise<void>;
}

const EventContext = createContext<EventState | null>(null);

export function EventProvider({ children }: { children: React.ReactNode }) {
  const { apiFetch, token } = useAuth();
  const [events, setEvents] = useState<AppEvent[]>([]);
  const [shifts, setShifts] = useState<Shift[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    if (!token) return;
    try {
      const response = await apiFetch("/api/events/");
      if (!response.ok) throw new Error(`events ${response.status}`);
      const all: AppEvent[] = await response.json();
      const sorted = [...all].sort((a, b) => b.id - a.id);
      setEvents(sorted);
      const active = sorted.find((e) => e.is_active) ?? sorted[0];
      if (active) {
        const shiftResponse = await apiFetch(`/api/shifts/?event=${active.id}`);
        if (!shiftResponse.ok) throw new Error(`shifts ${shiftResponse.status}`);
        const list: Shift[] = await shiftResponse.json();
        setShifts([...list].sort((a, b) => `${a.date} ${a.start_time}`.localeCompare(`${b.date} ${b.start_time}`)));
      } else {
        setShifts([]);
      }
      setError(null);
    } catch (err) {
      console.error("Error loading the event", err);
      setError("Kunne ikke laste arrangementet. Dra ned for å prøve igjen.");
    } finally {
      setLoading(false);
    }
  }, [apiFetch, token]);

  useEffect(() => {
    reload();
  }, [reload]);

  const value = useMemo(() => {
    const event = events.find((e) => e.is_active) ?? events[0] ?? null;
    const isOwner = event?.viewer_role === "owner";
    const isAdmin = isOwner || event?.viewer_role === "admin";
    // A leder runs the night like an admin; the server says the same (Event.is_checkin_staff).
    const isStaff = isAdmin || event?.viewer_role === "checkin_staff" || event?.viewer_role === "leder";
    const runsOppgaver = event?.viewer_runs_oppgaver ?? false;
    const isLeader = shifts.some((s) => s.is_led_by_viewer);
    return {
      event,
      shifts,
      loading,
      error,
      isStaff,
      runsOppgaver,
      isLeader,
      seesHendelser: isStaff || isLeader,
      reload,
    };
  }, [events, shifts, loading, error, reload]);

  return <EventContext.Provider value={value}>{children}</EventContext.Provider>;
}

export function useEvent() {
  const context = useContext(EventContext);
  if (!context) throw new Error("useEvent must be used inside EventProvider");
  return context;
}

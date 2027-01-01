import { useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { useAuth } from "./AuthContext";
import type { FloorVakt } from "./types";

const REFRESH_MS = 15_000;

/** The viewer's oppgave on the vakter running now, fetched again while the screen is open. */
export function useFloor(eventId: number | undefined) {
  const { apiFetch } = useAuth();
  const [vakter, setVakter] = useState<FloorVakt[]>([]);

  const reload = useCallback(async () => {
    if (!eventId) return;
    try {
      const response = await apiFetch(`/api/events/${eventId}/floor/`);
      if (response.status === 404) return setVakter([]); // a server without it yet
      if (!response.ok) throw new Error(`floor ${response.status}`);
      setVakter((await response.json()).vakter);
    } catch (err) {
      // The rest of «I dag» works without it; the next round tries again.
      console.error("Error loading pause and bytte", err);
    }
  }, [apiFetch, eventId]);

  useFocusEffect(
    useCallback(() => {
      reload();
      const timer = setInterval(reload, REFRESH_MS);
      return () => clearInterval(timer);
    }, [reload])
  );

  return { vakter, reload };
}

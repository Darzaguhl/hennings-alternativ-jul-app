import { useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { useAuth } from "./AuthContext";
import type { LiveLog } from "./types";

const REFRESH_MS = 15_000;

/** The vakter running now, fetched again while the screen is open. `data` stays null for someone who may not see it. */
export function useLive(eventId: number | undefined) {
  const { apiFetch } = useAuth();
  const [data, setData] = useState<LiveLog | null>(null);
  const [stale, setStale] = useState(false);

  const reload = useCallback(async () => {
    if (!eventId) return;
    try {
      const response = await apiFetch(`/api/events/${eventId}/live/`);
      if (response.status === 403) return setData(null);
      if (!response.ok) throw new Error(`live ${response.status}`);
      setData(await response.json());
      setStale(false);
    } catch (err) {
      console.error("Error loading the live view", err);
      setStale(true);
    }
  }, [apiFetch, eventId]);

  useFocusEffect(
    useCallback(() => {
      reload();
      const timer = setInterval(reload, REFRESH_MS);
      return () => clearInterval(timer);
    }, [reload])
  );

  return { data, stale, reload };
}

import { useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { useAuth } from "./AuthContext";
import type { Messages } from "./types";

/** The volunteer's beskjeder, asked for each time the screen is opened. */
export function useMessages() {
  const { apiFetch } = useAuth();
  const [data, setData] = useState<Messages | null>(null);
  const [failed, setFailed] = useState(false);

  const reload = useCallback(async () => {
    try {
      const response = await apiFetch("/api/users/me/messages/");
      if (!response.ok) throw new Error(`messages ${response.status}`);
      setData(await response.json());
      setFailed(false);
    } catch (err) {
      console.error("Error loading the messages", err);
      setFailed(true);
    }
  }, [apiFetch]);

  useFocusEffect(
    useCallback(() => {
      reload();
    }, [reload])
  );

  return { data, failed, reload };
}

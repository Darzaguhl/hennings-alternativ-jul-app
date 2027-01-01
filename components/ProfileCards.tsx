import { useFocusEffect, useRouter } from "expo-router";
import React, { useCallback, useState } from "react";
import { Text } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { useEvent } from "../utils/EventContext";
import { dayLabel, timeRange, todayIso } from "../utils/format";
import type { History, Schedule } from "../utils/types";
import { useMessages } from "../utils/useMessages";
import VolunteerCard, { CardVakt } from "./VolunteerCard";
import { Button, Card, text } from "./ui/kit";

// What the volunteer card says: the oppgave given today, else what they are placed on or signed up for next.
const vaktForCard = (schedule: Schedule | null): CardVakt | null => {
  if (!schedule) return null;
  const today = todayIso();
  const given = schedule.assignments.find((a) => a.date === today);
  if (given) {
    return {
      label: "I DAG",
      oppgave: given.skill_name,
      detail: `${given.shift_title} · ${timeRange(given.start_time, given.end_time)}`,
      color: given.color,
    };
  }
  const placed = schedule.planned?.[0];
  if (placed) {
    return {
      label: "NESTE VAKT",
      oppgave: placed.skill_name,
      detail: `${placed.shift_title} · ${dayLabel(placed.date)}`,
      color: placed.color,
    };
  }
  const [next] = schedule.signups
    .filter((s) => s.date >= today)
    .sort((a, b) => `${a.date} ${a.start_time}`.localeCompare(`${b.date} ${b.start_time}`));
  return next ? { label: "NESTE VAKT", oppgave: next.shift_title, detail: dayLabel(next.date) } : null;
};

// «Beskjeder», «Frivilligkortet» and «Julene dine», on the profile.
export default function ProfileCards() {
  const { apiFetch, currentUser } = useAuth();
  const { event, isLeader } = useEvent();
  const router = useRouter();
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [history, setHistory] = useState<History | null>(null);
  const [showCard, setShowCard] = useState(false);
  const { data: messages } = useMessages();

  // Both are niceties: without an answer the card has only the name, and the history is left out.
  const load = useCallback(async () => {
    const read = async (url: string) => {
      const response = await apiFetch(url).catch(() => null);
      return response?.ok ? response.json().catch(() => null) : null;
    };
    const [mine, past] = await Promise.all([
      event ? read(`/api/events/${event.id}/my-schedule/`) : null,
      read("/api/users/me/history/"),
    ]);
    if (mine) setSchedule(mine);
    if (past) setHistory(past);
  }, [apiFetch, event]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  const earned = history?.achievements.filter((a) => a.earned_on).length ?? 0;

  return (
    <>
      <Card>
        <Text style={text.label}>BESKJEDER</Text>
        <Text style={text.muted}>
          {messages?.unread
            ? `${messages.unread} ${messages.unread === 1 ? "ny beskjed" : "nye beskjeder"}.`
            : "Det du har fått beskjed om, på ett sted."}
        </Text>
        <Button label="Se beskjedene" variant="secondary" onPress={() => router.push("/beskjeder")} />
      </Card>

      {event ? (
        <>
          <Card>
            <Text style={text.label}>FRIVILLIGKORTET</Text>
            <Text style={text.muted}>Navnet ditt, oppgaven og fargen på navneskiltet.</Text>
            <Button label="Vis kortet" variant="secondary" onPress={() => setShowCard(true)} />
          </Card>
          <VolunteerCard
            visible={showCard}
            onClose={() => setShowCard(false)}
            user={currentUser}
            role={isLeader ? "Oppgaveleder" : "Frivillig"}
            eventTitle={event.title}
            vakt={vaktForCard(schedule)}
          />
        </>
      ) : null}

      {history ? (
        <Card>
          <Text style={text.label}>JULENE DINE</Text>
          <Text style={text.muted}>
            {history.totals.vakter
              ? `${history.totals.vakter} ${history.totals.vakter === 1 ? "vakt" : "vakter"} over ${history.totals.juler} ${history.totals.juler === 1 ? "jul" : "juler"}${
                  history.achievements_on ? ` · ${earned} ${earned === 1 ? "prestasjon" : "prestasjoner"}` : ""
                }`
              : "Vaktene du møter på samles her."}
          </Text>
          <Button label="Se julene dine" variant="secondary" onPress={() => router.push("/historie")} />
        </Card>
      ) : null}
    </>
  );
}

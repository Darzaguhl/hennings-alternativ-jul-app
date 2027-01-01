import { useFocusEffect, useRouter } from "expo-router";
import * as WebBrowser from "expo-web-browser";
import React, { useCallback, useState } from "react";
import { ActivityIndicator, Image, StyleSheet, Text, View } from "react-native";
import CheckinSection from "../../../components/CheckinSection";
import PlacementFeedback from "../../../components/PlacementFeedback";
import VaktDetails from "../../../components/VaktDetails";
import VolunteerCard, { CardVakt } from "../../../components/VolunteerCard";
import { Badge, Button, Card, EmptyState, Screen, text } from "../../../components/ui/kit";
import { theme } from "../../../constants/theme";
import { useEvent } from "../../../utils/EventContext";
import { dayLabel, errorMessage, timeRange, todayIso } from "../../../utils/format";
import type { History, Schedule, ScheduleEntry } from "../../../utils/types";
import { useAuth } from "../../../utils/AuthContext";

// The viewer's signups, one group per vakt, in time order.
const byShift = (entries: ScheduleEntry[]) => {
  const groups = new Map<number, ScheduleEntry[]>();
  entries.forEach((e) => groups.set(e.shift, [...(groups.get(e.shift) ?? []), e]));
  return [...groups.values()].sort((a, b) =>
    `${a[0].date} ${a[0].start_time}`.localeCompare(`${b[0].date} ${b[0].start_time}`)
  );
};

export default function TodayScreen() {
  const { apiFetch, currentUser } = useAuth();
  const { event, loading, error, reload, isLeader } = useEvent();
  const [history, setHistory] = useState<History | null>(null);
  const [showCard, setShowCard] = useState(false);
  const router = useRouter();
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const [stationBusy, setStationBusy] = useState(false);
  const [stationError, setStationError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);

  const load = useCallback(async () => {
    if (!event) return;
    try {
      const response = await apiFetch(`/api/events/${event.id}/my-schedule/`);
      if (!response.ok) throw new Error(`my-schedule ${response.status}`);
      setSchedule(await response.json());
      setScheduleError(null);
      setUpdatedAt(new Date());
      // A nicety: the screen works without it.
      const past = await apiFetch("/api/users/me/history/").catch(() => null);
      if (past?.ok) setHistory(await past.json());
    } catch (err) {
      console.error("Error loading the schedule", err);
      setScheduleError("Kunne ikke laste vaktene dine. Dra ned for å prøve igjen.");
    }
  }, [apiFetch, event]);

  // Someone else may have checked us in or given us an oppgave since last time.
  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  // The honor system: nobody checks. Saying so again takes it back.
  const saySo = useCallback(
    async (shift: number, on: boolean) => {
      setStationBusy(true);
      setStationError(null);
      try {
        const response = await apiFetch(`/api/shifts/${shift}/on-station/`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ on }),
        });
        if (!response.ok) setStationError(errorMessage(await response.json().catch(() => null), "Det gikk ikke. Prøv igjen."));
        await load();
      } catch (err) {
        console.error("Error saying på plass", err);
        setStationError("Fikk ikke kontakt. Prøv igjen.");
      } finally {
        setStationBusy(false);
      }
    },
    [apiFetch, load]
  );

  const refresh = useCallback(async () => {
    await reload();
    await load();
  }, [reload, load]);

  const today = todayIso();
  const assignedToday = schedule?.assignments.filter((a) => a.date === today) ?? [];
  const upcoming = byShift(schedule?.signups.filter((s) => s.date >= today) ?? []);
  const [next, ...later] = upcoming;

  // What the volunteer card says: the oppgave given today, else what they are placed on or signed up for next.
  const given = assignedToday[0];
  const placedNext = schedule?.planned?.[0];
  const cardVakt: CardVakt | null = given
    ? {
        label: "I DAG",
        oppgave: given.skill_name,
        detail: `${given.shift_title} · ${timeRange(given.start_time, given.end_time)}`,
        color: given.color,
      }
    : placedNext
      ? {
          label: "NESTE VAKT",
          oppgave: placedNext.skill_name,
          detail: `${placedNext.shift_title} · ${dayLabel(placedNext.date)}`,
          color: placedNext.color,
        }
      : next
        ? { label: "NESTE VAKT", oppgave: next[0].shift_title, detail: dayLabel(next[0].date) }
        : null;
  const earned = history?.achievements.filter((a) => a.earned_on).length ?? 0;

  return (
    <Screen title="I dag" subtitle={dayLabel(today)} onRefresh={refresh} updatedAt={updatedAt}>
      {error || scheduleError ? <Text style={text.error}>{error ?? scheduleError}</Text> : null}
      {loading || (event && !schedule && !scheduleError) ? (
        <ActivityIndicator color={theme.primary} />
      ) : !event ? (
        <EmptyState icon="calendar-outline" title="Ingen arrangement ennå" text="Kom tilbake når årets jul er lagt ut." />
      ) : schedule ? (
        <>
          <CheckinSection
            mode="self"
            eventId={event.id}
                checkedInAt={schedule.checked_in_at}
            vakt={schedule.current_shift?.title}
            onResolved={load}
          />

          {assignedToday.map((a) => (
            <Card key={a.slot} style={styles.highlight}>
              <Text style={text.label}>DIN OPPGAVE I DAG</Text>
              <Text style={text.heading}>{a.skill_name}</Text>
              <Text style={text.muted}>
                {a.shift_title} · {timeRange(a.start_time, a.end_time)}
              </Text>
              {a.leader_cards && a.leader_cards.length > 0 ? (
                <View style={styles.row}>
                  <Text style={text.label}>{a.leader_cards.length === 1 ? "LEDER" : "LEDERE"}</Text>
                  {a.leader_cards.map((leader) => (
                    <View key={leader.name} style={styles.leader}>
                      {leader.photo ? <Image source={{ uri: leader.photo }} style={styles.leaderPhoto} /> : null}
                      <Text style={text.strong}>{leader.name}</Text>
                    </View>
                  ))}
                </View>
              ) : a.leaders && a.leaders.length > 0 ? (
                <Text style={text.strong}>
                  {a.leaders.length === 1 ? "Leder" : "Ledere"}: {a.leaders.join(", ")}
                </Text>
              ) : null}
              {schedule.station_checkin && a.shift === schedule.current_shift?.id ? (
                <View style={styles.badges}>
                  {a.on_station ? (
                    <>
                      <Badge label="På plass" tone="success" />
                      <Button label="Angre" variant="secondary" busy={stationBusy} onPress={() => saySo(a.shift, false)} />
                    </>
                  ) : (
                    <Button label="Jeg er på plass" busy={stationBusy} onPress={() => saySo(a.shift, true)} />
                  )}
                </View>
              ) : null}
              <VaktDetails
                color={a.color}
                mealStart={a.meal_start}
                mealEnd={a.meal_end}
                mealNote={a.meal_note}
                instructions={a.instructions}
              />
              {stationError ? <Text style={text.error}>{stationError}</Text> : null}
            </Card>
          ))}
          {schedule.checked_in_at && !assignedToday.some((a) => a.shift === schedule.current_shift?.id) && (
            <Card>
              <Text style={text.label}>DIN OPPGAVE I DAG</Text>
              <Text style={text.strong}>Venter på oppgave</Text>
              <Text style={text.muted}>En leder gir deg en oppgave. Den dukker opp her.</Text>
            </Card>
          )}

          {(schedule.planned ?? []).length > 0 && (
            <Card style={styles.highlight}>
              <Text style={text.label}>DIN PLASSERING</Text>
              <Text style={text.muted}>Slik er du satt opp. Du hører hvem som leder når du sjekker inn.</Text>
              {(schedule.planned ?? []).map((p) => (
                <View key={p.shift} style={styles.row}>
                  <Text style={text.heading}>{p.skill_name}</Text>
                  <Text style={text.muted}>
                    {p.shift_title} · {dayLabel(p.date)} · {timeRange(p.start_time, p.end_time)}
                  </Text>
                  <Text style={text.muted}>
                    Innsjekk åpner {p.checkin_opens.slice(0, 5)}
                    {p.checkin_closes ? ` og stenger ${p.checkin_closes.slice(0, 5)}` : ""}
                  </Text>
                  <VaktDetails
                    color={p.color}
                    mealStart={p.meal_start}
                    mealEnd={p.meal_end}
                    mealNote={p.meal_note}
                    instructions={p.instructions}
                  />
                  <PlacementFeedback eventId={event.id} shift={p.shift} />
                </View>
              ))}
            </Card>
          )}

          {next ? (
            <Card>
              <Text style={text.label}>NESTE VAKT</Text>
              <Text style={text.heading}>{next[0].shift_title}</Text>
              <Text style={text.muted}>
                {dayLabel(next[0].date)} · {timeRange(next[0].start_time, next[0].end_time)}
              </Text>
              <View style={styles.badges}>
                {next.map((s) => (
                  <Badge key={s.slot} label={s.skill_name} />
                ))}
                {next[0].approval === "waiting" && <Badge tone="warning" label="Venter på godkjenning" />}
              </View>
              <VaktDetails mealStart={next[0].meal_start} mealEnd={next[0].meal_end} mealNote={next[0].meal_note} />
            </Card>
          ) : (
            <EmptyState icon="calendar-outline" title="Ingen vakter ennå" text="Meld deg på vakter og oppgaver under Vakter.">
              <Button label="Se vakter" onPress={() => router.push("/vakter")} />
            </EmptyState>
          )}

          {later.length > 0 && (
            <Card>
              <Text style={text.label}>SENERE</Text>
              {later.map((group) => (
                <View key={group[0].shift} style={styles.row}>
                  <Text style={text.strong}>{group[0].shift_title}</Text>
                  <Text style={text.muted}>
                    {dayLabel(group[0].date)} · {timeRange(group[0].start_time, group[0].end_time)} ·{" "}
                    {group.map((s) => s.skill_name).join(", ")}
                    {group[0].approval === "waiting" ? " · venter på godkjenning" : ""}
                  </Text>
                </View>
              ))}
            </Card>
          )}

          {schedule.video_url ? (
            <Card>
              <Text style={text.label}>FØR DIN FØRSTE VAKT</Text>
              <Text style={text.muted}>Film: hva du kan forvente som frivillig.</Text>
              <Button label="Se filmen" variant="secondary" onPress={() => WebBrowser.openBrowserAsync(schedule.video_url!)} />
            </Card>
          ) : null}

          {schedule.map ? (
            <Card>
              <Text style={text.label}>KART OVER HUSET</Text>
              <Text style={text.muted}>Se hvor ting er, og hvor oppgavene er.</Text>
              <Button label="Vis kartet" variant="secondary" onPress={() => router.push("/kart")} />
            </Card>
          ) : null}

          {schedule.volunteer_info?.trim() ? (
            <Card>
              <Text style={text.label}>PRAKTISK INFORMASJON</Text>
              <Text style={text.body}>{schedule.volunteer_info.trim()}</Text>
            </Card>
          ) : null}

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
            vakt={cardVakt}
          />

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

          <Card>
            <Text style={text.label}>LAGER</Text>
            <Text style={text.muted}>Har du tatt imot noe? Ta bilde og registrer det.</Text>
            <Button label="Registrer en gjenstand" variant="secondary" onPress={() => router.push("/lager")} />
          </Card>
        </>
      ) : null}
    </Screen>
  );
}

const styles = StyleSheet.create({
  highlight: { borderColor: theme.accent, borderWidth: 2 },
  badges: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  row: { gap: 2 },
  leader: { flexDirection: "row", alignItems: "center", gap: 8 },
  leaderPhoto: { width: 40, height: 40, borderRadius: 20 },
});

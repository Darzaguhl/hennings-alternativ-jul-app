import { useFocusEffect, useRouter } from "expo-router";
import * as WebBrowser from "expo-web-browser";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import Avatar from "../../../components/Avatar";
import CheckinSection from "../../../components/CheckinSection";
import NowControls from "../../../components/NowControls";
import PlacementFeedback, { SentFeedback } from "../../../components/PlacementFeedback";
import VaktDetails from "../../../components/VaktDetails";
import { Badge, Button, Card, EmptyState, Screen, text } from "../../../components/ui/kit";
import { theme } from "../../../constants/theme";
import { useEvent } from "../../../utils/EventContext";
import { dayLabel, errorMessage, timeRange, todayIso } from "../../../utils/format";
import type { Schedule, ScheduleEntry } from "../../../utils/types";
import { useAuth } from "../../../utils/AuthContext";
import { useFloor } from "../../../utils/useFloor";
import { useMessages } from "../../../utils/useMessages";

// The viewer's signups, one group per vakt, in time order.
const byShift = (entries: ScheduleEntry[]) => {
  const groups = new Map<number, ScheduleEntry[]>();
  entries.forEach((e) => groups.set(e.shift, [...(groups.get(e.shift) ?? []), e]));
  return [...groups.values()].sort((a, b) =>
    `${a[0].date} ${a[0].start_time}`.localeCompare(`${b[0].date} ${b[0].start_time}`)
  );
};

export default function TodayScreen() {
  const { apiFetch } = useAuth();
  const { event, loading, error, reload } = useEvent();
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

  // The vakter running now, asked again while the screen is open. A new oppgave there means the rest is old too.
  const { vakter: floorVakter, reload: reloadFloor } = useFloor(event?.id);
  const { data: messages, reload: reloadMessages } = useMessages();
  const unread = messages?.unread ?? 0;
  const newest = messages?.messages.find((m) => m.unread);
  const placements = floorVakter.map((v) => `${v.shift}:${v.slot}`).join();
  const seen = useRef(placements);
  useEffect(() => {
    if (seen.current === placements) return;
    seen.current = placements;
    load();
    reloadMessages();
  }, [placements, load, reloadMessages]);

  const refresh = useCallback(async () => {
    await reload();
    await Promise.all([load(), reloadFloor(), reloadMessages()]);
  }, [reload, load, reloadFloor, reloadMessages]);

  const today = todayIso();
  // A vakt that runs past midnight is still «today» while it is on.
  const assignedToday =
    schedule?.assignments.filter((a) => a.date === today || floorVakter.some((v) => v.shift === a.shift)) ?? [];
  const upcoming = byShift(schedule?.signups.filter((s) => s.date >= today) ?? []);
  const [next, ...later] = upcoming;

  return (
    <Screen title="I dag" subtitle={dayLabel(today)} onRefresh={refresh} updatedAt={updatedAt}>
      {error || scheduleError ? <Text style={text.error}>{error ?? scheduleError}</Text> : null}
      {newest ? (
        <Card style={styles.highlight}>
          <Text style={text.label}>{unread === 1 ? "NY BESKJED" : `${unread} NYE BESKJEDER`}</Text>
          <Text style={text.strong}>{newest.title}</Text>
          <Text style={text.muted} numberOfLines={3}>
            {newest.body}
          </Text>
          <Button label="Les" onPress={() => router.push("/beskjeder")} />
        </Card>
      ) : null}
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

          {assignedToday.map((a) => {
            const now = floorVakter.find((v) => v.shift === a.shift && v.slot === a.slot);
            const resting = now?.request?.kind === "pause" && now.request.status === "approved";
            return (
            <Card key={a.slot} style={styles.highlight}>
              <View style={styles.title}>
                <Text style={text.label}>{now ? "NÅ" : "DIN OPPGAVE I DAG"}</Text>
                {resting && <Badge label="På pause" tone="warning" />}
              </View>
              <Text style={text.heading}>{a.skill_name}</Text>
              <Text style={text.muted}>
                {a.shift_title} · {timeRange(a.start_time, a.end_time)}
              </Text>
              {a.leader_cards && a.leader_cards.length > 0 ? (
                <View style={styles.row}>
                  <Text style={text.label}>{a.leader_cards.length === 1 ? "LEDER" : "LEDERE"}</Text>
                  {a.leader_cards.map((leader) => (
                    <View key={leader.name} style={styles.leader}>
                      <Avatar person={leader} onlyPhoto />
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
              <SentFeedback items={(schedule.feedback ?? []).filter((f) => f.shift === a.shift)} />
              {stationError ? <Text style={text.error}>{stationError}</Text> : null}
              {now && event ? <NowControls eventId={event.id} vakt={now} onChanged={reloadFloor} /> : null}
            </Card>
            );
          })}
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
                  <SentFeedback items={(schedule.feedback ?? []).filter((f) => f.shift === p.shift)} />
                  <PlacementFeedback eventId={event.id} shift={p.shift} onSent={load} />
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
  title: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", gap: 8 },
  badges: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  row: { gap: 2 },
  leader: { flexDirection: "row", alignItems: "center", gap: 8 },
});

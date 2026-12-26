import { Ionicons } from "@expo/vector-icons";
import { useFocusEffect } from "expo-router";
import React, { useCallback, useState } from "react";
import { ActivityIndicator, Modal, StyleSheet, Switch, Text, TextInput, TouchableOpacity, View } from "react-native";
import { Badge, Button, Card, EmptyState, Screen, text } from "../../components/ui/kit";
import { colors, fonts, theme } from "../../constants/theme";
import { useEvent } from "../../utils/EventContext";
import { dayLabel, errorMessage, timeRange, todayIso } from "../../utils/format";
import type { OppgaveSlot, Schedule, Shift } from "../../utils/types";
import { useAuth } from "../AuthContext";

export default function VakterScreen() {
  const { apiFetch } = useAuth();
  const { event, shifts, reload } = useEvent();
  const [slots, setSlots] = useState<OppgaveSlot[]>([]);
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [view, setView] = useState<"all" | "mine">("all");
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  // Shown in the card it belongs to, so the reason a signup was refused stays put.
  const [problem, setProblem] = useState<{ shift: number; message: string } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);

  const [asking, setAsking] = useState<{ slot: OppgaveSlot; shift: Shift } | null>(null);
  const [hasExperience, setHasExperience] = useState(false);
  const [experienceNotes, setExperienceNotes] = useState("");

  const load = useCallback(async () => {
    if (!event) return;
    try {
      const [slotResponse, scheduleResponse] = await Promise.all([
        apiFetch(`/api/oppgave-slots/?event=${event.id}`),
        apiFetch(`/api/events/${event.id}/my-schedule/`),
      ]);
      if (!slotResponse.ok || !scheduleResponse.ok) throw new Error("load failed");
      setSlots(await slotResponse.json());
      setSchedule(await scheduleResponse.json());
      setLoadError(null);
      setUpdatedAt(new Date());
    } catch (err) {
      console.error("Error loading vakter", err);
      setLoadError("Kunne ikke laste vaktene. Dra ned for å prøve igjen.");
    }
  }, [apiFetch, event]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  const refresh = useCallback(async () => {
    await reload();
    await load();
  }, [reload, load]);

  const send = useCallback(
    async (slot: OppgaveSlot, action: "signup" | "withdraw", body: object = {}) => {
      setBusy(slot.id);
      setProblem(null);
      try {
        const response = await apiFetch(`/api/oppgave-slots/${slot.id}/${action}/`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (!response.ok) {
          const reply = await response.json().catch(() => null);
          setProblem({ shift: slot.shift, message: errorMessage(reply, "Det gikk ikke. Prøv igjen.") });
        }
        await load();
      } catch (err) {
        console.error(`Error on ${action}`, err);
        setProblem({ shift: slot.shift, message: "Fikk ikke kontakt. Prøv igjen." });
      } finally {
        setBusy(null);
      }
    },
    [apiFetch, load]
  );

  const signUp = (slot: OppgaveSlot, shift: Shift) => {
    if (!shift.is_critical) return send(slot, "signup");
    setHasExperience(false);
    setExperienceNotes("");
    setAsking({ slot, shift });
  };

  const today = todayIso();
  const mySlots = new Set(schedule?.signups.map((s) => s.slot));
  const assignedSlots = new Set(schedule?.assignments.map((a) => a.slot));
  const slotsFor = (shiftId: number) => slots.filter((s) => s.shift === shiftId);
  const visible = shifts.filter((s) => view === "all" || slotsFor(s.id).some((slot) => mySlots.has(slot.id)));
  const days = [...new Set(visible.map((s) => s.date))];

  return (
    <Screen title="Vakter" subtitle="Trykk på en vakt for å velge oppgaver" onRefresh={refresh} updatedAt={updatedAt}>
      <View style={styles.segmented}>
        {(
          [
            ["all", "Alle"],
            ["mine", "Mine"],
          ] as const
        ).map(([value, label]) => (
          <TouchableOpacity
            key={value}
            accessibilityRole="button"
            accessibilityState={{ selected: view === value }}
            style={[styles.segment, view === value && styles.segmentActive]}
            onPress={() => setView(value)}
          >
            <Text style={[styles.segmentText, view === value && styles.segmentTextActive]}>{label}</Text>
          </TouchableOpacity>
        ))}
      </View>

      {loadError ? <Text style={text.error}>{loadError}</Text> : null}
      {!schedule && !loadError ? <ActivityIndicator color={theme.primary} /> : null}

      {schedule && visible.length === 0 ? (
        <EmptyState
          icon="calendar-outline"
          title={view === "mine" ? "Ingen vakter ennå" : "Ingen vakter lagt ut"}
          text={view === "mine" ? "Velg «Alle» for å melde deg på." : "Kom tilbake senere."}
        />
      ) : null}

      {schedule &&
        days.map((day) => (
          <View key={day} style={styles.day}>
            <Text style={text.label}>{dayLabel(day).toUpperCase()}</Text>
            {visible
              .filter((s) => s.date === day)
              .map((shift) => {
                // In the order of priority, as the server lists them.
                const own = (schedule?.signups ?? []).filter((s) => s.shift === shift.id);
                const expanded = open === shift.id;
                const count = schedule.vakt_counts?.[shift.id];
                const missing = count?.needed ? Math.max(count.needed - count.signed_up, 0) : 0;
                return (
                  <Card key={shift.id}>
                    <TouchableOpacity
                      accessibilityRole="button"
                      accessibilityState={{ expanded }}
                      style={styles.shiftHeader}
                      onPress={() => setOpen(expanded ? null : shift.id)}
                    >
                      <View style={styles.shiftText}>
                        <Text style={text.strong}>{shift.title}</Text>
                        <Text style={text.muted}>{timeRange(shift.start_time, shift.end_time)}</Text>
                        {count ? (
                          <Text style={[text.muted, missing > 0 && styles.missing]}>
                            {count.needed ? `${count.signed_up} av ${count.needed} påmeldt` : `${count.signed_up} påmeldt`}
                            {missing > 0 && shift.date >= today ? ` · mangler ${missing}` : ""}
                          </Text>
                        ) : null}
                      </View>
                      <Ionicons name={expanded ? "chevron-up" : "chevron-down"} size={20} color={colors.ink400} />
                    </TouchableOpacity>
                    {(own.length > 0 || shift.is_critical) && (
                      <View style={styles.badges}>
                        {own.map((s) => (
                          <Badge
                            key={s.slot}
                            tone="success"
                            label={`${s.choice ? `${s.choice}. ` : ""}${s.skill_name}${assignedSlots.has(s.slot) ? " · tildelt" : ""}`}
                          />
                        ))}
                        {own[0]?.approval === "waiting" && <Badge tone="warning" label="Venter på godkjenning" />}
                        {shift.is_critical && <Badge tone="warning" label="Krever erfaring" />}
                      </View>
                    )}
                    {problem?.shift === shift.id ? <Text style={text.error}>{problem.message}</Text> : null}
                    {expanded && slotsFor(shift.id).length > 0 && shift.date >= today ? (
                      <Text style={text.muted}>
                        Velg i den rekkefølgen du helst vil: den første er førstevalget. «Hva som helst» kan legges til i tillegg.
                      </Text>
                    ) : null}
                    {expanded && slotsFor(shift.id).length === 0 ? (
                      <Text style={text.muted}>Ingen oppgaver er lagt på denne vakten ennå.</Text>
                    ) : null}
                    {expanded &&
                      slotsFor(shift.id).map((slot) => {
                        const signedUp = mySlots.has(slot.id);
                        const past = shift.date < today;
                        return (
                          <View key={slot.id} style={styles.slot}>
                            <View style={styles.shiftText}>
                              <Text style={text.body}>{slot.skill_name}</Text>
                              {schedule.vakt_counts === null ? null : (
                                <Text style={text.muted}>
                                  {slot.capacity === null
                                    ? `${slot.signup_count} påmeldt`
                                    : `${slot.signup_count} av ${slot.capacity} påmeldt`}
                                </Text>
                              )}
                            </View>
                            {past ? null : signedUp ? (
                              <Button
                                label="Meld av"
                                variant="secondary"
                                busy={busy === slot.id}
                                onPress={() => send(slot, "withdraw")}
                              />
                            ) : (
                              <Button
                                label={slot.is_full ? "Full" : "Meld på"}
                                disabled={slot.is_full}
                                busy={busy === slot.id}
                                onPress={() => signUp(slot, shift)}
                              />
                            )}
                          </View>
                        );
                      })}
                  </Card>
                );
              })}
          </View>
        ))}

      <Modal transparent animationType="slide" visible={!!asking} onRequestClose={() => setAsking(null)}>
        <View style={styles.overlay}>
          <Card>
            <Text style={text.heading}>{asking?.shift.title}</Text>
            <Text style={text.body}>Denne vakten krever erfaring. Har du relevant erfaring eller utdanning?</Text>
            <View style={styles.switchRow}>
              <Text style={[text.body, styles.shiftText]}>Jeg har relevant erfaring</Text>
              <Switch value={hasExperience} onValueChange={setHasExperience} />
            </View>
            <TextInput
              style={styles.input}
              placeholder="Fortell kort om erfaringen (valgfritt)"
              placeholderTextColor={colors.ink400}
              value={experienceNotes}
              onChangeText={setExperienceNotes}
              multiline
            />
            <Button
              label="Meld på"
              onPress={() => {
                const current = asking;
                setAsking(null);
                if (current) {
                  send(current.slot, "signup", {
                    has_relevant_experience: hasExperience,
                    experience_notes: experienceNotes.trim(),
                  });
                }
              }}
            />
            <Button label="Avbryt" variant="secondary" onPress={() => setAsking(null)} />
          </Card>
        </View>
      </Modal>
    </Screen>
  );
}

const styles = StyleSheet.create({
  segmented: { flexDirection: "row", backgroundColor: colors.cream200, borderRadius: 14, padding: 4 },
  segment: { flex: 1, alignItems: "center", paddingVertical: 9, borderRadius: 11 },
  segmentActive: { backgroundColor: theme.surface },
  segmentText: { fontFamily: fonts.bodySemiBold, color: theme.textMuted },
  segmentTextActive: { color: theme.primaryDark },
  day: { gap: 8 },
  shiftHeader: { flexDirection: "row", alignItems: "center", gap: 10 },
  shiftText: { flex: 1, gap: 2 },
  badges: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  missing: { color: colors.red600, fontFamily: fonts.bodySemiBold },
  slot: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingTop: 10,
    borderTopWidth: 1,
    borderTopColor: theme.border,
  },
  overlay: { flex: 1, justifyContent: "center", padding: 20, backgroundColor: "rgba(0,0,0,0.4)" },
  switchRow: { flexDirection: "row", alignItems: "center", gap: 12 },
  input: {
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: 12,
    padding: 12,
    minHeight: 80,
    textAlignVertical: "top",
    fontSize: 15,
    color: theme.text,
    backgroundColor: theme.background,
  },
});

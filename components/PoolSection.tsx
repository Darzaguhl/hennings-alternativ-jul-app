import { useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { theme } from "../constants/theme";
import { clock, displayName, errorMessage } from "../utils/format";
import type { OppgaveSlot, UserSummary } from "../utils/types";
import Avatar from "./Avatar";
import { Badge, Button, Card, text } from "./ui/kit";

interface Candidate {
  id: number;
  oppgave_slot: OppgaveSlot;
  shift: { is_critical: boolean };
  has_relevant_experience: boolean | null;
  experience_notes: string;
}

interface PoolEntry {
  // One entry per check-in: a person can wait for two vakter.
  id: number;
  shift: { id: number; title: string } | null;
  user: UserSummary;
  checked_in_at: string;
  wishes?: string[];
  candidates: Candidate[];
  // Every oppgave on the vakter where the person chose "hva som helst".
  open_slots?: OppgaveSlot[];
  suggested_oppgave_slot: OppgaveSlot | null;
}

const isFull = (slot: OppgaveSlot) => slot.capacity !== null && slot.assigned_count >= slot.capacity;

// What this person can be given. An oppgave leader can only place people on the
// oppgaver they lead.
const assignable = (entry: PoolEntry, leaderOnly: boolean) => {
  const slots = [...entry.candidates.map((c) => c.oppgave_slot), ...(entry.open_slots ?? [])];
  return slots.filter(
    (slot, i) => slots.findIndex((other) => other.id === slot.id) === i && (!leaderOnly || slot.is_led_by_viewer)
  );
};

export default function PoolSection({ eventId, leaderOnly }: { eventId: number; leaderOnly: boolean }) {
  const { apiFetch } = useAuth();
  const [entries, setEntries] = useState<PoolEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const response = await apiFetch(`/api/events/${eventId}/pool/`);
      if (!response.ok) throw new Error(`pool ${response.status}`);
      setEntries(await response.json());
      setError(null);
    } catch (err) {
      console.error("Error loading pool", err);
      setError("Kunne ikke laste poolen.");
    }
  }, [apiFetch, eventId]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  const assign = useCallback(
    async (userId: number, slotId: number, entryId: number) => {
      setBusy(`${entryId}-${slotId}`);
      try {
        const response = await apiFetch(`/api/events/${eventId}/assign/`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ user_id: userId, oppgave_slot_id: slotId }),
        });
        if (!response.ok) {
          const body = await response.json().catch(() => null);
          await load();
          setError(errorMessage(body, "Kunne ikke tildele oppgaven."));
          return;
        }
        await load();
      } catch (err) {
        console.error("Error assigning", err);
        setError("Fikk ikke kontakt. Prøv igjen.");
      } finally {
        setBusy(null);
      }
    },
    [apiFetch, eventId, load]
  );

  return (
    <View style={styles.section}>
      <View style={styles.header}>
        <Text style={text.label}>POOL – VENTER PÅ OPPGAVE</Text>
        <TouchableOpacity accessibilityRole="button" onPress={load}>
          <Text style={styles.refresh}>Oppdater</Text>
        </TouchableOpacity>
      </View>
      {error ? <Text style={text.error}>{error}</Text> : null}
      {entries === null ? (
        error ? null : <ActivityIndicator color={theme.primary} />
      ) : entries.length === 0 ? (
        <Card>
          <Text style={text.muted}>Ingen venter akkurat nå.</Text>
        </Card>
      ) : (
        entries.map((entry) => {
          const slots = assignable(entry, leaderOnly);
          const experience = entry.candidates.find((c) => c.shift.is_critical);
          return (
            <Card key={entry.id}>
              <View>
                <Avatar person={entry.user} size={36} onlyPhoto />
                <Text style={text.strong}>{displayName(entry.user)}</Text>
                <Text style={text.muted}>
                  {entry.shift ? `${entry.shift.title} · ` : ""}Sjekket inn kl. {clock(entry.checked_in_at)}
                </Text>
              </View>
              {experience ? (
                <Badge
                  tone={experience.has_relevant_experience ? "success" : "warning"}
                  label={experience.has_relevant_experience ? "Har erfaring" : "Uerfaren"}
                />
              ) : null}
              {entry.user.experience_notes ? <Text style={text.muted}>{entry.user.experience_notes}</Text> : null}
              {entry.wishes?.length ? <Text style={text.muted}>Ønsker: {entry.wishes.join(", ")}</Text> : null}
              {slots.length === 0 ? (
                <Text style={text.muted}>
                  {leaderOnly ? "Oppgavelederen, admin eller koordinator må plassere." : "Ikke påmeldt noe i dag. Tildel i admin-dashboardet."}
                </Text>
              ) : (
                slots.map((slot) => {
                  const suggested = entry.suggested_oppgave_slot?.id === slot.id;
                  return (
                    <View key={slot.id} style={styles.slot}>
                      <View style={styles.slotText}>
                        <Text style={text.body}>{slot.skill_name}</Text>
                        <Text style={text.muted}>
                          {slot.shift_title}
                          {slot.capacity !== null ? ` · ${slot.assigned_count} av ${slot.capacity}` : ""}
                          {suggested ? " · foreslått" : ""}
                        </Text>
                      </View>
                      <Button
                        label={isFull(slot) ? "Full" : "Tildel"}
                        variant={suggested ? "primary" : "secondary"}
                        disabled={isFull(slot)}
                        busy={busy === `${entry.id}-${slot.id}`}
                        onPress={() => assign(entry.user.id, slot.id, entry.id)}
                      />
                    </View>
                  );
                })
              )}
            </Card>
          );
        })
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  section: { gap: 10 },
  header: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  refresh: { color: theme.primary, fontWeight: "600" },
  slot: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingTop: 10,
    borderTopWidth: 1,
    borderTopColor: theme.border,
  },
  slotText: { flex: 1, gap: 2 },
});

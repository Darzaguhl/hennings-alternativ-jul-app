import { useFocusEffect } from "expo-router";
import React, { useCallback, useState } from "react";
import { StyleSheet, Switch, Text, TextInput, TouchableOpacity, View } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { colors, fonts, theme } from "../constants/theme";
import { clock } from "../utils/format";
import type { LiveLog, LogEntry } from "../utils/types";
import { Badge, Button, Card, text } from "./ui/kit";

const REFRESH_MS = 30_000;

interface Draft {
  shift: number;
  slot: number | null;
  kind: string;
  text: string;
  urgent: boolean;
}

const detail = async (response: Response, fallback: string) =>
  (await response.json().catch(() => null))?.detail ?? fallback;

/**
 * «Meld hendelse» and the list of what has been reported on the vakter running now, for leaders on the floor.
 * Renders nothing for someone who may not see them.
 */
export default function HendelserSection({ eventId }: { eventId: number }) {
  const { apiFetch } = useAuth();
  const [data, setData] = useState<LiveLog | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [resolution, setResolution] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const response = await apiFetch(`/api/events/${eventId}/live/`);
      if (response.status === 403) return setData(null);
      if (!response.ok) throw new Error(`live ${response.status}`);
      setData(await response.json());
    } catch (err) {
      console.error("Error loading hendelser", err);
    }
  }, [apiFetch, eventId]);

  useFocusEffect(
    useCallback(() => {
      load();
      const timer = setInterval(load, REFRESH_MS);
      return () => clearInterval(timer);
    }, [load])
  );

  if (!data) return null;
  const vakter = data.running ?? [];
  const log = data.log ?? [];
  const unfinished = log.filter((e) => e.closed_at === null).length;

  const start = () => {
    // Their own oppgave on the vakt that started last, ready to be changed.
    const vakt = [...vakter].reverse().find((v) => v.stations.some((s) => s.mine)) ?? vakter[vakter.length - 1];
    const mine = vakt.stations.find((s) => s.mine);
    setError("");
    setDraft({ shift: vakt.shift.id, slot: mine?.id ?? null, kind: "", text: "", urgent: false });
  };

  const send = async () => {
    if (!draft) return;
    if (!draft.kind || !draft.text.trim()) {
      setError("Velg hva det gjelder, og skriv hva som har skjedd.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch(`/api/events/${eventId}/incidents/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...draft, text: draft.text.trim() }),
      });
      if (!response.ok) throw new Error(await detail(response, "Kunne ikke sende hendelsen."));
      setDraft(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kunne ikke sende hendelsen.");
    } finally {
      setBusy(false);
    }
  };

  const handle = async (entry: LogEntry) => {
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch(`/api/events/${eventId}/incidents/${entry.id}/handle/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resolution: resolution.trim() }),
      });
      if (!response.ok) throw new Error(await detail(response, "Kunne ikke lagre."));
      setOpen(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kunne ikke lagre.");
    } finally {
      setBusy(false);
    }
  };

  const chip = (key: string, label: string, on: boolean, onPress: () => void) => (
    <TouchableOpacity
      key={key}
      accessibilityRole="button"
      accessibilityState={{ selected: on }}
      style={[styles.chip, on && styles.chipOn]}
      onPress={onPress}
    >
      <Text style={[styles.chipText, on && styles.chipTextOn]}>{label}</Text>
    </TouchableOpacity>
  );

  return (
    <Card>
      <View style={styles.header}>
        <Text style={text.heading}>Hendelser</Text>
        {unfinished > 0 && <Badge label={`${unfinished} åpne`} tone="warning" />}
      </View>

      {!draft && vakter.length > 0 && <Button label="Meld hendelse" onPress={start} />}

      {draft && (
        <View style={styles.form}>
          {vakter.map((v) => (
            <View key={v.shift.id} style={styles.group}>
              <Text style={text.muted}>{v.shift.title}</Text>
              <View style={styles.chips}>
                {[{ id: null, name: "Hele vakten" }, ...v.stations].map((s) =>
                  chip(`${v.shift.id}:${s.id}`, s.name, draft.shift === v.shift.id && draft.slot === s.id, () =>
                    setDraft({ ...draft, shift: v.shift.id, slot: s.id })
                  )
                )}
              </View>
            </View>
          ))}
          <Text style={text.muted}>Hva gjelder det?</Text>
          <View style={styles.chips}>
            {data.incident_kinds.map((k) =>
              chip(k.value, k.label, draft.kind === k.value, () => setDraft({ ...draft, kind: k.value }))
            )}
          </View>
          <TextInput
            style={[styles.input, styles.message]}
            value={draft.text}
            onChangeText={(value) => setDraft({ ...draft, text: value })}
            placeholder="Hva har skjedd?"
            accessibilityLabel="Hva har skjedd?"
            multiline
            maxLength={1000}
          />
          <Text style={text.muted}>Alle ledere på vakten kan lese det. Ikke skriv navn på gjester eller frivillige.</Text>
          <View style={styles.urgent}>
            <Text style={text.body}>Haster</Text>
            <Switch
              accessibilityLabel="Haster"
              value={draft.urgent}
              onValueChange={(urgent) => setDraft({ ...draft, urgent })}
            />
          </View>
          <Button label="Send" onPress={send} busy={busy} />
          <Button label="Avbryt" variant="secondary" onPress={() => setDraft(null)} />
        </View>
      )}

      {error ? <Text style={text.error}>{error}</Text> : null}
      {log.length === 0 && <Text style={text.muted}>Ingenting er meldt.</Text>}

      {log.map((entry) => {
        const done = entry.closed_at !== null;
        const expanded = open === entry.key;
        const kind = data.incident_kinds.find((k) => k.value === entry.kind)?.label ?? "Hent hjelp";
        const line =
          entry.type === "help" ? `Ber om ${entry.needed} til${entry.text ? ` · ${entry.text}` : ""}` : entry.text;
        return (
          <View key={entry.key} style={styles.entry}>
            <TouchableOpacity
              accessibilityRole="button"
              accessibilityState={{ expanded }}
              onPress={() => {
                setOpen(expanded ? null : entry.key);
                setResolution("");
              }}
              style={styles.group}
            >
              <View style={styles.header}>
                <Text style={text.muted}>
                  {clock(new Date(entry.created_at))} · {entry.name || "Hele vakten"} · {kind}
                </Text>
                {entry.urgent && !done && <Badge label="Haster" tone="critical" />}
                {done && <Badge label={entry.type === "help" ? "Lukket" : "Løst"} tone="success" />}
              </View>
              <Text style={[text.body, done && styles.done]} numberOfLines={expanded ? undefined : 1}>
                {line}
              </Text>
              <Text style={styles.by} numberOfLines={1}>
                {[entry.by && `Meldt av ${entry.by}`, entry.vakt].filter(Boolean).join(" · ")}
              </Text>
            </TouchableOpacity>

            {expanded && done && entry.type === "incident" && (
              <Text style={text.muted}>
                Løst {clock(new Date(entry.closed_at!))}
                {entry.closed_by ? ` av ${entry.closed_by}` : ""}
                {entry.resolution ? ` · ${entry.resolution}` : ""}
              </Text>
            )}
            {expanded && entry.can_close && (
              <View style={styles.group}>
                <TextInput
                  style={styles.input}
                  value={resolution}
                  onChangeText={setResolution}
                  placeholder="Hva ble gjort? (valgfritt)"
                  accessibilityLabel="Hva ble gjort?"
                  maxLength={300}
                />
                <Button label="Marker som løst" variant="secondary" onPress={() => handle(entry)} busy={busy} />
              </View>
            )}
          </View>
        );
      })}
    </Card>
  );
}

const styles = StyleSheet.create({
  header: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 8 },
  form: { gap: 10, backgroundColor: colors.cream50, borderRadius: 14, padding: 12 },
  group: { gap: 4 },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: {
    paddingHorizontal: 12,
    paddingVertical: 9,
    borderRadius: 999,
    borderWidth: 1,
    borderColor: theme.border,
    backgroundColor: theme.surface,
  },
  chipOn: { backgroundColor: theme.primary, borderColor: theme.primary },
  chipText: { fontSize: 14, fontFamily: fonts.bodyMedium, color: theme.text },
  chipTextOn: { color: colors.cream50 },
  input: {
    backgroundColor: theme.surface,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: 12,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 15,
    fontFamily: fonts.body,
    color: theme.text,
  },
  message: { minHeight: 90, textAlignVertical: "top" },
  urgent: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  entry: { borderTopWidth: 1, borderTopColor: theme.border, paddingTop: 10, gap: 6 },
  done: { color: theme.textMuted },
  by: { fontSize: 12, fontFamily: fonts.body, color: colors.ink400 },
});

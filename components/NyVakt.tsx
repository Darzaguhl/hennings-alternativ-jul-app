import DateTimePicker, { DateTimePickerAndroid } from "@react-native-community/datetimepicker";
import { useState } from "react";
import { Modal, Platform, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { colors, theme } from "../constants/theme";
import { dayLabel, errorMessage } from "../utils/format";
import { Button, Card, text } from "./ui/kit";

const pad = (value: number) => `${value}`.padStart(2, "0");
const toDate = (value: Date) => `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
const toTime = (value: Date) => `${pad(value.getHours())}:${pad(value.getMinutes())}`;

type Field = "date" | "start" | "end";

// Add a vakt from the phone. Oppgaver and leaders are set in the dashboard.
export default function NyVakt({ eventId, onCreated }: { eventId: number; onCreated: () => void }) {
  const { apiFetch } = useAuth();
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [values, setValues] = useState<Record<Field, Date>>({ date: new Date(), start: new Date(), end: new Date() });
  const [capacity, setCapacity] = useState("");
  const [critical, setCritical] = useState(false);
  const [picking, setPicking] = useState<Field | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const set = (field: Field, value: Date) => setValues((prev) => ({ ...prev, [field]: value }));

  const close = () => {
    setOpen(false);
    setTitle("");
    setCapacity("");
    setCritical(false);
    setPicking(null);
    setError(null);
  };

  const pick = (field: Field) => {
    const mode = field === "date" ? "date" : "time";
    if (Platform.OS === "android") {
      DateTimePickerAndroid.open({
        value: values[field],
        mode,
        is24Hour: true,
        onChange: (_e, value) => value && set(field, value),
      });
    } else {
      setPicking(field);
    }
  };

  const save = async () => {
    if (!title.trim()) return setError("Gi vakten et navn.");
    setSaving(true);
    setError(null);
    try {
      const response = await apiFetch("/api/shifts/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          event: eventId,
          title: title.trim(),
          date: toDate(values.date),
          start_time: toTime(values.start),
          end_time: toTime(values.end),
          criticality: critical ? "critical" : "normal",
          ...(Number(capacity) > 0 ? { capacity: Number(capacity) } : {}),
        }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(errorMessage(body, "Kunne ikke lage vakten."));
      }
      close();
      onCreated();
    } catch (err: any) {
      setError(err?.message ?? "Kunne ikke lage vakten.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <Text style={text.label}>VAKTER</Text>
      <Text style={text.muted}>Oppgaver, ledere og regler settes i admin-dashboardet.</Text>
      <Button label="Ny vakt" variant="secondary" onPress={() => setOpen(true)} />

      <Modal transparent animationType="slide" visible={open} onRequestClose={close}>
        <View style={styles.overlay}>
          <Card style={styles.sheet}>
            <ScrollView contentContainerStyle={styles.form} keyboardShouldPersistTaps="handled">
              <Text style={text.heading}>Ny vakt</Text>
              <TextInput
                style={styles.input}
                placeholder="Navn, for eksempel Vakt 8"
                placeholderTextColor={colors.ink400}
                value={title}
                onChangeText={setTitle}
              />
              {(
                [
                  ["date", `Dato: ${dayLabel(toDate(values.date))}`],
                  ["start", `Fra: ${toTime(values.start)}`],
                  ["end", `Til: ${toTime(values.end)}`],
                ] as const
              ).map(([field, label]) => (
                <TouchableOpacity key={field} style={styles.input} onPress={() => pick(field)}>
                  <Text style={text.body}>{label}</Text>
                </TouchableOpacity>
              ))}
              {Platform.OS === "ios" && picking && (
                <View>
                  <DateTimePicker
                    value={values[picking]}
                    mode={picking === "date" ? "date" : "time"}
                    display="spinner"
                    locale="nb-NO"
                    textColor={theme.text}
                    onChange={(_e, value) => value && set(picking, value)}
                  />
                  <Button label="Ferdig" variant="secondary" onPress={() => setPicking(null)} />
                </View>
              )}
              <TextInput
                style={styles.input}
                placeholder="Plasser (valgfritt)"
                placeholderTextColor={colors.ink400}
                keyboardType="number-pad"
                value={capacity}
                onChangeText={setCapacity}
              />
              <Button
                label={critical ? "Krever erfaring: ja" : "Krever erfaring: nei"}
                variant="secondary"
                onPress={() => setCritical((v) => !v)}
              />
              {error ? <Text style={text.error}>{error}</Text> : null}
              <Button label="Lagre" busy={saving} onPress={save} />
              <Button label="Avbryt" variant="secondary" onPress={close} />
            </ScrollView>
          </Card>
        </View>
      </Modal>
    </Card>
  );
}

const styles = StyleSheet.create({
  overlay: { flex: 1, justifyContent: "center", padding: 20, backgroundColor: "rgba(0,0,0,0.4)" },
  sheet: { maxHeight: "90%" },
  form: { gap: 12 },
  input: {
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: 12,
    padding: 12,
    fontSize: 15,
    color: theme.text,
    backgroundColor: theme.background,
  },
});

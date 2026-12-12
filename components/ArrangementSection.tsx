import { useCallback, useMemo, useState } from "react";
import { Alert, KeyboardAvoidingView, Modal, Platform, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import DateTimePicker, { DateTimePickerAndroid, DateTimePickerEvent } from "@react-native-community/datetimepicker";
import { useAuth } from "../app/AuthContext";
import { theme } from "../constants/theme";
import { useEvent } from "../utils/EventContext";
import { clock, dayLabel } from "../utils/format";
import type { AppEvent, CheckinMode } from "../utils/types";
import { Badge, Button, Card, text } from "./ui/kit";

const CHECKIN_MODE_OPTIONS: { value: CheckinMode; label: string }[] = [
  { value: "event_qr", label: "Felles kode (skanner selv)" },
  { value: "personal_qr", label: "Personlig QR (ansvarlig skanner)" },
];

const combineDateAndTime = (current: Date | null, mode: "date" | "time", incoming: Date) => {
  if (mode === "date") {
    const next = new Date(incoming);
    if (current) next.setHours(current.getHours(), current.getMinutes(), 0, 0);
    return next;
  }
  const base = current ? new Date(current) : new Date();
  base.setHours(incoming.getHours(), incoming.getMinutes(), 0, 0);
  base.setSeconds(0, 0);
  return base;
};

// The events (one per year): edit, create, activate and delete. Admins only.
export default function ArrangementSection() {
  const { apiFetch } = useAuth();
  const { events, isAdmin, isOwner, reload } = useEvent();
  const [picked, setPicked] = useState<number | null>(null);
  const [switching, setSwitching] = useState(false);

  const [showFormModal, setShowFormModal] = useState(false);
  const [formMode, setFormMode] = useState<"edit" | "create">("edit");
  const [saving, setSaving] = useState(false);
  const [formTitle, setFormTitle] = useState("");
  const [formDescription, setFormDescription] = useState("");
  const [formCheckinMode, setFormCheckinMode] = useState<CheckinMode>("event_qr");
  const [formDateTime, setFormDateTime] = useState<Date | null>(null);
  const [pickerMode, setPickerMode] = useState<"date" | "time" | null>(null);
  const [showPicker, setShowPicker] = useState(false);
  const [iosPickerValue, setIosPickerValue] = useState(() => new Date());

  const event = useMemo(
    () => events.find((e) => e.id === picked) ?? events.find((e) => e.is_active) ?? events[0] ?? null,
    [events, picked]
  );

  const formatDateOnly = (value: Date | null) =>
    value
      ? `${dayLabel(`${value.getFullYear()}-${`${value.getMonth() + 1}`.padStart(2, "0")}-${`${value.getDate()}`.padStart(2, "0")}`)} ${value.getFullYear()}`
      : null;
  const formatTimeOnly = (value: Date | null) => (value ? clock(value) : null);

  const openPicker = useCallback(
    (mode: "date" | "time") => {
      if (Platform.OS === "android") {
        DateTimePickerAndroid.open({
          value: formDateTime ?? new Date(),
          mode,
          is24Hour: true,
          onChange: (_e, date) => {
            if (!date) return;
            setFormDateTime((prev) => combineDateAndTime(prev, mode, date));
          },
        });
        return;
      }
      setIosPickerValue(formDateTime ?? new Date());
      setPickerMode(mode);
      setShowPicker(true);
    },
    [formDateTime]
  );

  const openFormModal = useCallback(
    (mode: "edit" | "create" = "edit") => {
      const editingExisting = mode === "edit" && !!event;
      setFormMode(editingExisting ? "edit" : "create");
      if (editingExisting && event) {
        setFormTitle(event.title);
        setFormDescription(event.description ?? "");
        setFormCheckinMode(event.checkin_mode ?? "event_qr");
        setFormDateTime(event.date ? new Date(event.date) : null);
      } else {
        setFormTitle("");
        setFormDescription("");
        setFormCheckinMode("event_qr");
        setFormDateTime(null);
      }
      setShowFormModal(true);
    },
    [event]
  );

  const closeFormModal = useCallback(() => {
    setShowFormModal(false);
    setShowPicker(false);
    setPickerMode(null);
    setSaving(false);
  }, []);

  const handleSave = useCallback(async () => {
    const title = formTitle.trim();
    if (!title) {
      Alert.alert("Mangler navn", "Gi arrangementet et navn.");
      return;
    }

    const payload: Record<string, unknown> = {
      title,
      description: formDescription.trim(),
      checkin_mode: formCheckinMode,
    };
    if (formDateTime) payload.date = formDateTime.toISOString();

    setSaving(true);
    try {
      const editingExisting = formMode === "edit" && !!event;
      const url = editingExisting ? `/api/events/${event!.id}/` : "/api/events/";
      const method = editingExisting ? "PATCH" : "POST";
      const response = await apiFetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body?.detail ?? "Kunne ikke lagre arrangementet.");
      }
      const saved: AppEvent = await response.json();
      setPicked(saved.id);
      await reload();
      closeFormModal();
    } catch (err: any) {
      console.error("Error saving event", err);
      Alert.alert("Feil", err?.message ?? "Kunne ikke lagre arrangementet.");
      setSaving(false);
    }
  }, [apiFetch, event, formMode, formTitle, formDescription, formCheckinMode, formDateTime, closeFormModal, reload]);

  const handleDelete = useCallback(() => {
    if (!event) return;
    Alert.alert(
      "Slette arrangementet?",
      `«${event.title}» slettes med alle vakter og all innsjekk. Dette kan ikke angres.`,
      [
        { text: "Avbryt", style: "cancel" },
        {
          text: "Slett",
          style: "destructive",
          onPress: async () => {
            try {
              const response = await apiFetch(`/api/events/${event.id}/`, { method: "DELETE" });
              if (!response.ok) {
                const body = await response.json().catch(() => ({}));
                throw new Error(body?.detail ?? "Kunne ikke slette arrangementet.");
              }
              setPicked(null);
              await reload();
            } catch (err: any) {
              console.error(err);
              Alert.alert("Feil", err?.message ?? "Kunne ikke slette arrangementet.");
            }
          },
        },
      ]
    );
  }, [apiFetch, event, reload]);

  const handleActivate = useCallback(async () => {
    if (!event) return;
    setSwitching(true);
    try {
      const response = await apiFetch(`/api/events/${event.id}/activate/`, { method: "POST" });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body?.detail ?? "Kunne ikke aktivere arrangementet.");
      }
      await reload();
    } catch (err: any) {
      console.error("Error activating event", err);
      Alert.alert("Feil", err?.message ?? "Kunne ikke aktivere arrangementet.");
    } finally {
      setSwitching(false);
    }
  }, [apiFetch, event, reload]);

  const handleDeactivate = useCallback(async () => {
    if (!event) return;
    setSwitching(true);
    try {
      const response = await apiFetch(`/api/events/${event.id}/deactivate/`, { method: "POST" });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body?.detail ?? "Kunne ikke deaktivere arrangementet.");
      }
      await reload();
    } catch (err: any) {
      console.error("Error deactivating event", err);
      Alert.alert("Feil", err?.message ?? "Kunne ikke deaktivere arrangementet.");
    } finally {
      setSwitching(false);
    }
  }, [apiFetch, event, reload]);

  const eventYearLabel = (candidate: AppEvent) => {
    const year = candidate.date ? new Date(candidate.date).getFullYear() : NaN;
    return Number.isNaN(year) ? candidate.title : `${year}`;
  };

  const formModal = (
    <Modal transparent animationType="slide" visible={showFormModal} onRequestClose={closeFormModal}>
      <View style={styles.modalOverlay}>
        <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={styles.modalContainer}>
          <View style={styles.modalContent}>
            <Text style={styles.modalTitle}>
              {formMode === "edit" && event ? "Endre arrangementet" : "Nytt arrangement"}
            </Text>
            <ScrollView contentContainerStyle={styles.modalScroll}>
              <TextInput style={styles.input} placeholder="Navn" value={formTitle} onChangeText={setFormTitle} />

              <Text style={styles.modalSectionHeading}>Dato og tid</Text>
              <View style={styles.selectorGroup}>
                <TouchableOpacity style={styles.selectorButton} onPress={() => openPicker("date")}>
                  <Text style={styles.selectorText}>{formatDateOnly(formDateTime) ?? "Velg dato"}</Text>
                </TouchableOpacity>
                <TouchableOpacity style={styles.selectorButton} onPress={() => openPicker("time")}>
                  <Text style={styles.selectorText}>{formatTimeOnly(formDateTime) ?? "Velg tid (valgfritt)"}</Text>
                </TouchableOpacity>
                {formDateTime && (
                  <TouchableOpacity style={styles.clearButton} onPress={() => setFormDateTime(null)}>
                    <Text style={styles.clearButtonText}>Fjern dato</Text>
                  </TouchableOpacity>
                )}
                {Platform.OS === "ios" && showPicker && pickerMode && (
                  <View style={styles.iosPickerWrapper}>
                    <DateTimePicker
                      value={iosPickerValue}
                      mode={pickerMode}
                      display="spinner"
                      themeVariant="dark"
                      locale="nb-NO"
                      textColor="#ffffff"
                      onChange={(evt: DateTimePickerEvent, date?: Date) => {
                        if (evt.type === "dismissed" || !date) return;
                        setIosPickerValue(date);
                      }}
                      style={styles.iosPicker}
                    />
                    <View style={styles.iosPickerActions}>
                      <TouchableOpacity
                        onPress={() => {
                          setFormDateTime((prev) => combineDateAndTime(prev, pickerMode, iosPickerValue));
                          setShowPicker(false);
                          setPickerMode(null);
                        }}
                      >
                        <Text style={styles.iosPickerActionText}>Ferdig</Text>
                      </TouchableOpacity>
                    </View>
                  </View>
                )}
              </View>

              <Text style={styles.modalSectionHeading}>Innsjekk</Text>
              <View style={styles.chipWrap}>
                {CHECKIN_MODE_OPTIONS.map((option) => (
                  <TouchableOpacity
                    key={option.value}
                    style={[styles.chip, formCheckinMode === option.value && styles.chipSelected]}
                    onPress={() => setFormCheckinMode(option.value)}
                  >
                    <Text style={[styles.chipText, formCheckinMode === option.value && styles.chipTextSelected]}>
                      {option.label}
                    </Text>
                  </TouchableOpacity>
                ))}
              </View>

              <Text style={styles.modalSectionHeading}>Beskrivelse</Text>
              <TextInput
                style={[styles.input, styles.multilineInput]}
                multiline
                placeholder="Om arrangementet"
                value={formDescription}
                onChangeText={setFormDescription}
              />
            </ScrollView>

            <View style={styles.modalButtons}>
              <TouchableOpacity style={[styles.modalButton, styles.cancelButton]} onPress={closeFormModal} disabled={saving}>
                <Text style={styles.cancelButtonText}>Avbryt</Text>
              </TouchableOpacity>
              <TouchableOpacity style={[styles.modalButton, styles.saveButton]} onPress={handleSave} disabled={saving}>
                <Text style={styles.saveButtonText}>{saving ? "Lagrer …" : "Lagre"}</Text>
              </TouchableOpacity>
            </View>
          </View>
        </KeyboardAvoidingView>
      </View>
    </Modal>
  );

  return (
    <Card>
      <Text style={text.label}>ARRANGEMENT</Text>
      {events.length > 1 && (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chips}>
          {events.map((e) => (
            <TouchableOpacity
              key={e.id}
              style={[styles.chip, e.id === event?.id && styles.chipSelected]}
              onPress={() => setPicked(e.id)}
            >
              <Text style={[styles.chipText, e.id === event?.id && styles.chipTextSelected]}>{eventYearLabel(e)}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
      )}
      {event && (
        <>
          <Text style={text.strong}>{event.title}</Text>
          <Badge
            tone={event.is_active ? "success" : "neutral"}
            label={event.is_active ? "Aktivt – vises på nettsiden og i appen" : "Ikke aktivt"}
          />
          <Button label="Endre" variant="secondary" onPress={() => openFormModal("edit")} />
          {isOwner && (
            <>
              <Button
                label={event.is_active ? "Deaktiver" : "Aktiver"}
                variant="secondary"
                busy={switching}
                onPress={event.is_active ? handleDeactivate : handleActivate}
              />
              <Button label="Slett arrangement" variant="danger" onPress={handleDelete} />
            </>
          )}
        </>
      )}
      {isAdmin && <Button label="Nytt arrangement" variant="secondary" onPress={() => openFormModal("create")} />}
      {formModal}
    </Card>
  );
}

const styles = StyleSheet.create({
  eventChip: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderRadius: 20,
    paddingVertical: 6,
    paddingHorizontal: 14,
    borderWidth: 1,
    borderColor: "#d0d7e2",
    backgroundColor: "#fff",
  },
  eventChipAdd: {
    borderRadius: 20,
    paddingVertical: 6,
    paddingHorizontal: 14,
    borderWidth: 1,
    borderColor: "#d0d7e2",
    borderStyle: "dashed",
  },
  modalOverlay: { flex: 1, backgroundColor: "rgba(0,0,0,0.4)", justifyContent: "center", padding: 20 },
  modalContainer: { flex: 1, justifyContent: "center" },
  modalContent: { backgroundColor: "#fff", borderRadius: 16, padding: 20, gap: 16, maxHeight: "90%" },
  modalTitle: { fontSize: 20, fontWeight: "700", textAlign: "center" },
  modalScroll: { gap: 14 },
  modalSectionHeading: { fontSize: 15, fontWeight: "600", color: "#0f172a" },
  input: { borderWidth: 1, borderColor: "#d0d7e2", borderRadius: 8, padding: 12, fontSize: 16, backgroundColor: "#f8fafc", color: "#0f172a" },
  multilineInput: { minHeight: 80, textAlignVertical: "top" },
  selectorGroup: { gap: 10 },
  selectorButton: { borderWidth: 1, borderColor: "#d0d7e2", borderRadius: 10, paddingVertical: 10, paddingHorizontal: 14, backgroundColor: "#f8fafc" },
  selectorText: { color: "#0f172a", fontWeight: "500" },
  clearButton: { alignSelf: "flex-start" },
  clearButtonText: { color: "#ef4444", fontWeight: "600" },
  iosPickerWrapper: { width: "100%", backgroundColor: "#0f172a", borderRadius: 16, marginTop: 12, paddingVertical: 12, paddingHorizontal: 10, gap: 8, borderWidth: 1, borderColor: "rgba(201,154,61,0.35)" },
  iosPicker: { alignSelf: "stretch", backgroundColor: "transparent" },
  iosPickerActions: { alignItems: "flex-end" },
  iosPickerActionText: { color: theme.accentLight, fontWeight: "600" },
  chipWrap: { flexDirection: "row", flexWrap: "wrap", columnGap: 8, rowGap: 8 },
  chip: { borderRadius: 20, paddingVertical: 6, paddingHorizontal: 14, borderWidth: 1, borderColor: "#d0d7e2", backgroundColor: "#fff" },
  chipSelected: { backgroundColor: theme.primary, borderColor: theme.primary },
  chipText: { color: "#1f2937", fontSize: 14, fontWeight: "500" },
  chipTextSelected: { color: "#f8fafc" },
  modalButtons: { flexDirection: "row", justifyContent: "flex-end", gap: 12 },
  modalButton: { paddingHorizontal: 16, paddingVertical: 10, borderRadius: 8 },
  cancelButton: { backgroundColor: "#e2e8f0" },
  cancelButtonText: { color: "#334155", fontWeight: "500" },
  saveButton: { backgroundColor: theme.accent },
  saveButtonText: { color: theme.primaryDark, fontWeight: "600" },
  chips: { flexDirection: "row", gap: 8 },
});

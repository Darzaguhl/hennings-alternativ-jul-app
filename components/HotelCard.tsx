import { useFocusEffect } from "expo-router";
import React, { useCallback, useState } from "react";
import { Pressable, StyleSheet, Text, TextInput, View } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { colors, theme } from "../constants/theme";
import { dayLabel, errorMessage } from "../utils/format";
import { Button, Card, text } from "./ui/kit";

type Room = { id: number; hotel: string; check_in: string; check_out: string; rooms: number; confirmed: boolean };
type Asking = {
  can_ask: boolean;
  nights: string[];
  request: { nights: string[]; note: string; status: "waiting" | "pending" | "booked" | "declined" } | null;
};

// A night is named by the morning after: «natt til 25.» is the one you check in on the 24th.
const nightTo = (night: string) => {
  const next = new Date(`${night}T12:00:00`);
  next.setDate(next.getDate() + 1);
  const month = String(next.getMonth() + 1).padStart(2, "0");
  return `Natt til ${dayLabel(`${next.getFullYear()}-${month}-${String(next.getDate()).padStart(2, "0")}`).toLowerCase()}`;
};

const ANSWER = {
  waiting: "Sendt. Vi gir beskjed når vi har svar.",
  pending: "Vi har spurt hotellet. Du får beskjed når det er bekreftet.",
  booked: "Du har fått rom.",
  declined: "Vi kunne dessverre ikke tilby rom.",
};

// Your own hotel rooms, and «Trenger du hotell?». Nothing is shown to someone who has no room and cannot ask.
export function HotelCard() {
  const { apiFetch } = useAuth();
  const [rooms, setRooms] = useState<Room[]>([]);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [nights, setNights] = useState<string[]>([]);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const show = useCallback((state: Asking) => {
    setAsking(state);
    setNights(state.request?.nights ?? []);
    setNote(state.request?.note ?? "");
  }, []);

  useFocusEffect(
    useCallback(() => {
      let gone = false;
      const read = (path: string, keep: (body: any) => void) =>
        apiFetch(path)
          .then((response) => (response.ok ? response.json() : null))
          .then((body) => {
            if (!gone && body) keep(body);
          })
          .catch(() => {}); // no connection: keep what is already shown
      read("/api/my-hotel/", setRooms);
      read("/api/my-hotel-request/", show);
      return () => {
        gone = true;
      };
    }, [apiFetch, show]),
  );

  const save = async (method: "PUT" | "DELETE") => {
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch("/api/my-hotel-request/", {
        method,
        headers: { "Content-Type": "application/json" },
        body: method === "PUT" ? JSON.stringify({ nights: [...nights].sort(), note }) : undefined,
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) setError(errorMessage(body, "Kunne ikke sende. Prøv igjen."));
      else show(body);
    } catch {
      setError("Kunne ikke sende. Sjekk nettforbindelsen.");
    } finally {
      setBusy(false);
    }
  };

  if (!rooms.length && !asking?.can_ask) return null;
  return (
    <Card>
      <Text style={text.label}>HOTELL</Text>
      {rooms.map((room) => (
        <React.Fragment key={room.id}>
          <Text style={text.heading}>{room.hotel || "Hotell kommer"}</Text>
          <Text style={text.muted}>
            {dayLabel(room.check_in)} – {dayLabel(room.check_out)}
            {room.rooms > 1 ? ` · ${room.rooms} rom` : ""}
          </Text>
          <Text style={text.muted}>{room.confirmed ? "Bekreftet" : "Venter på bekreftelse fra hotellet"}</Text>
        </React.Fragment>
      ))}

      {asking?.can_ask ? (
        <>
          <Text style={text.heading}>{asking.request ? "Du har bedt om rom" : "Trenger du hotell?"}</Text>
          {asking.request ? <Text style={text.muted}>{ANSWER[asking.request.status]}</Text> : null}
          <Text style={text.muted}>Velg nettene du trenger rom.</Text>
          <View style={styles.nights}>
            {asking.nights.map((night) => {
              const on = nights.includes(night);
              return (
                <Pressable
                  key={night}
                  accessibilityRole="button"
                  accessibilityState={{ selected: on }}
                  onPress={() => setNights(on ? nights.filter((n) => n !== night) : [...nights, night])}
                  style={[styles.night, on && styles.nightOn]}
                >
                  <Text style={on ? styles.nightTextOn : styles.nightText}>{nightTo(night)}</Text>
                </Pressable>
              );
            })}
          </View>
          <TextInput
            style={styles.input}
            value={note}
            onChangeText={setNote}
            placeholder="Noe vi bør vite? (valgfritt)"
            placeholderTextColor={colors.ink400}
            maxLength={300}
          />
          {error ? <Text style={text.error}>{error}</Text> : null}
          <Button label={asking.request ? "Lagre endring" : "Be om rom"} busy={busy} onPress={() => save("PUT")} />
          {asking.request ? <Button label="Trekk forespørselen" variant="danger" onPress={() => save("DELETE")} /> : null}
        </>
      ) : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  nights: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  night: { borderWidth: 1, borderColor: colors.ink400, borderRadius: 20, paddingHorizontal: 14, paddingVertical: 8 },
  nightOn: { backgroundColor: theme.text, borderColor: theme.text },
  nightText: { color: theme.text },
  nightTextOn: { color: theme.background },
  input: { borderWidth: 1, borderColor: colors.ink400, borderRadius: 10, padding: 10, color: theme.text },
});

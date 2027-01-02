import React, { useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { colors, fonts, theme } from "../constants/theme";
import { errorMessage } from "../utils/format";
import type { OwnFeedback } from "../utils/types";
import { Button, text } from "./ui/kit";

const MAX = 1000;

// «Tilbakemelding» on a placement they were told: they can't make it, would like another oppgave, have a
// question, or something the planners should know. The planners read it (and an AI may sort it for them);
// nobody answers automatically, and nothing changes until a person decides.
export default function PlacementFeedback({ eventId, shift, onSent }: { eventId: number; shift: number; onSent?: () => void }) {
  const { apiFetch } = useAuth();
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  const send = async () => {
    setBusy(true);
    setError(null);
    try {
      const response = await apiFetch(`/api/events/${eventId}/feedback/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ shift, message: message.trim() }),
      });
      if (!response.ok) {
        setError(errorMessage(await response.json().catch(() => null), "Det gikk ikke. Prøv igjen."));
        return;
      }
      setSent(true);
      setOpen(false);
      setMessage("");
      onSent?.();
    } catch (err) {
      console.error("Error sending feedback", err);
      setError("Fikk ikke kontakt. Prøv igjen.");
    } finally {
      setBusy(false);
    }
  };

  if (sent && !open) {
    return (
      <View style={styles.box}>
        <Text style={text.muted}>Takk, planleggerne har fått meldingen din. Du får ikke automatisk svar, men de leser alt.</Text>
        <Button label="Send en til" variant="secondary" onPress={() => setSent(false)} />
      </View>
    );
  }

  if (!open) return <Button label="Tilbakemelding" variant="secondary" onPress={() => setOpen(true)} />;

  return (
    <View style={styles.box}>
      <Text style={text.muted}>
        Vil du ha en annen oppgave, eller er det noe planleggerne bør vite? Skriv det her. Ikke skriv mer om helse enn du må.
      </Text>
      <Text style={text.muted}>Kan du ikke komme? Meld deg av under «Vakter». En tilbakemelding melder deg ikke av.</Text>
      <TextInput
        style={styles.input}
        value={message}
        onChangeText={(value) => setMessage(value.slice(0, MAX))}
        placeholder="Skriv her"
        placeholderTextColor={colors.ink400}
        multiline
        maxLength={MAX}
        accessibilityLabel="Tilbakemelding"
      />
      <Text style={styles.count}>
        {message.length}/{MAX}
      </Text>
      {error && <Text style={styles.error}>{error}</Text>}
      <Button label="Send" onPress={send} busy={busy} disabled={!message.trim()} />
      <Button label="Avbryt" variant="secondary" onPress={() => setOpen(false)} disabled={busy} />
    </View>
  );
}

// What one has written about a placement, and what has happened to it.
export function SentFeedback({ items }: { items: OwnFeedback[] }) {
  return items.map((f) => (
    <View key={f.id} style={styles.sent}>
      <Text style={text.muted}>Du skrev: {f.message}</Text>
      <Text style={f.reply ? text.strong : styles.state}>{f.reply ? `Svar: ${f.reply.text}` : f.read ? "✓ Lest" : "Sendt"}</Text>
    </View>
  ));
}

const styles = StyleSheet.create({
  sent: { borderLeftWidth: 3, borderLeftColor: colors.cream200, paddingLeft: 10, gap: 2 },
  state: { fontSize: 12, fontFamily: fonts.body, color: colors.ink400 },
  box: { gap: 8, marginTop: 4 },
  input: {
    borderWidth: 1.5,
    borderColor: colors.cream200,
    backgroundColor: colors.white,
    padding: 12,
    borderRadius: 10,
    fontFamily: fonts.body,
    fontSize: 15,
    color: theme.text,
    minHeight: 90,
    textAlignVertical: "top",
  },
  count: { fontSize: 12, fontFamily: fonts.body, color: colors.ink400, textAlign: "right" },
  error: { fontSize: 13, fontFamily: fonts.body, color: theme.danger },
});

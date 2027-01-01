import React, { useState } from "react";
import { StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { useAuth } from "../utils/AuthContext";
import { colors, fonts, theme } from "../constants/theme";
import { errorMessage } from "../utils/format";
import type { FloorVakt } from "../utils/types";
import { Button, text } from "./ui/kit";

const clock = (iso: string) => new Date(iso).toLocaleTimeString("nb-NO", { hour: "2-digit", minute: "2-digit" });

// «Trenger en pause», «Bytte oppgave» and «Bytte plass» on the card of a vakt one is at now. The leader of the oppgave answers
// (in Drift); the answer shows here, and nothing moves until they have.
export default function NowControls({
  eventId,
  vakt,
  onChanged,
}: {
  eventId: number;
  vakt: FloorVakt;
  onChanged: () => Promise<unknown>;
}) {
  const { apiFetch } = useAuth();
  const [form, setForm] = useState<"swap" | "rotate" | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const [note, setNote] = useState("");
  // Who stands on the wanted spot: someone's id, 0 for nobody, null until said.
  const [mate, setMate] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const leader = vakt.leaders.join(" og ") || "lederen";
  const request = vakt.request;

  const post = async (path: string, body: object | null) => {
    setBusy(true);
    setError(null);
    try {
      const response = await apiFetch(`/api/events/${eventId}/floor/${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!response.ok) {
        setError(errorMessage(await response.json().catch(() => null), "Det gikk ikke. Prøv igjen."));
      }
      await onChanged();
      return response.ok;
    } catch (err) {
      console.error("Error sending pause or bytte", err);
      setError("Fikk ikke kontakt. Prøv igjen.");
      return false;
    } finally {
      setBusy(false);
    }
  };

  const send = async (body: { kind: "swap" | "rotate"; to_slot?: number | null; mate?: number | null }) => {
    if (await post("", { shift: vakt.shift, note: note.trim(), ...body })) close();
  };
  const close = () => {
    setForm(null);
    setTarget(null);
    setNote("");
    setMate(null);
  };
  const chips = <T,>(items: { key: T; label: string }[], value: T | null, choose: (key: T) => void) => (
    <View style={styles.chips}>
      {items.map((item) => (
        <TouchableOpacity
          key={String(item.key)}
          accessibilityRole="button"
          accessibilityState={{ selected: value === item.key }}
          onPress={() => choose(item.key)}
          style={[styles.chip, value === item.key && styles.chosen]}
        >
          <Text style={[text.body, value === item.key && styles.chosenText]}>{item.label}</Text>
        </TouchableOpacity>
      ))}
    </View>
  );
  const noteField = (placeholder: string, label: string) => (
    <TextInput
      style={styles.input}
      value={note}
      onChangeText={setNote}
      placeholder={placeholder}
      placeholderTextColor={colors.ink400}
      accessibilityLabel={label}
      maxLength={120}
    />
  );

  const end = (label: string, variant: "primary" | "secondary" = "secondary") => (
    <Button label={label} variant={variant} busy={busy} onPress={() => post(`${request!.id}/end/`, null)} />
  );

  let body: React.ReactNode;
  if (request?.kind === "pause" && request.status === "approved") {
    body = (
      <View style={[styles.box, styles.good]}>
        <Text style={text.heading}>Pause. Tilbake innen {clock(request.back_by!)}</Text>
        <Text style={text.body}>{request.by_leader ? "Lederen har satt deg på pause." : "Pausen er godkjent."}</Text>
        {end("Jeg er tilbake", "primary")}
      </View>
    );
  } else if (request?.kind === "rotate" && request.status === "approved") {
    body = (
      <View style={[styles.box, styles.good]}>
        <Text style={text.strong}>Ja, du kan bytte plass.</Text>
        <Text style={text.body}>
          {request.note ? `Gå til ${request.note}. ` : `Avklar med ${leader} hvor du skal stå. `}
          {request.mate_name ? `Du bytter med ${request.mate_name}.` : ""}
        </Text>
        {end("Greit")}
      </View>
    );
  } else if (request?.status === "denied") {
    body = (
      <View style={styles.box}>
        <Text style={text.body}>
          {request.mate_said_no
            ? `${request.mate_name} vil helst bli. Du blir der du står.`
            : `${request.kind === "rotate" ? "Bli der du står" : `Du blir på ${vakt.skill_name}`} inntil videre. Snakk gjerne med ${leader}.`}
        </Text>
        {end("Greit")}
      </View>
    );
  } else if (request) {
    body = (
      <View style={[styles.box, styles.waiting]}>
        <Text style={text.strong}>
          {request.status === "mate"
            ? `Venter på ${request.mate_name}: bytte plass (${request.note || vakt.skill_name})`
            : request.status === "later"
            ? `Vent litt med ${request.kind === "pause" ? "pausen" : "å bytte plass"}. Du får beskjed.`
            : request.kind === "swap"
              ? `Venter på ${leader}: bytte til ${request.to_name}`
              : request.kind === "rotate"
                ? `Venter på ${leader}: bytte plass i ${vakt.skill_name}`
                : `Venter på ${leader} …`}
        </Text>
        {end("Trekk tilbake")}
      </View>
    );
  } else if (form === "rotate") {
    body = (
      <View style={styles.box}>
        <Text style={text.strong}>Hvor vil du heller stå?</Text>
        {vakt.spots.length > 0
          ? chips(vakt.spots.map((s) => ({ key: s, label: s })), note, setNote)
          : noteField("Skriv hvor i oppgaven", "Hvor vil du heller stå?")}
        <Text style={text.strong}>Hvem står der nå?</Text>
        {chips(
          [...vakt.teammates.map((t) => ({ key: t.id, label: t.name })), { key: 0, label: "Ingen, plassen er ledig" }],
          mate,
          setMate
        )}
        <Button
          label={mate ? `Spør ${vakt.teammates.find((t) => t.id === mate)?.name ?? ""}` : `Send til ${leader}`}
          busy={busy}
          disabled={mate === null || !note.trim()}
          onPress={() => send({ kind: "rotate", mate: mate || null })}
        />
        <Button label="Avbryt" variant="secondary" disabled={busy} onPress={close} />
      </View>
    );
  } else if (form === "swap" && vakt.targets.length > 0) {
    body = (
      <View style={styles.box}>
        <Text style={text.strong}>Hva vil du heller?</Text>
        {chips(vakt.targets.map((t) => ({ key: t.slot, label: t.name })), target, setTarget)}
        {noteField("Hvorfor? (valgfritt, ikke skriv om helse)", "Hvorfor vil du bytte?")}
        <Button
          label={`Send til ${leader}`}
          busy={busy}
          disabled={!vakt.targets.some((t) => t.slot === target)}
          onPress={() => send({ kind: "swap", to_slot: target })}
        />
        <Button label="Avbryt" variant="secondary" disabled={busy} onPress={close} />
      </View>
    );
  } else {
    body = (
      <>
        <Button label="Trenger en pause" busy={busy} onPress={() => post("", { shift: vakt.shift, kind: "pause" })} />
        <Button label="Bytte plass i oppgaven" variant="secondary" disabled={busy} onPress={() => setForm("rotate")} />
        {vakt.targets.length > 0 && (
          <Button label="Bytte oppgave" variant="secondary" disabled={busy} onPress={() => setForm("swap")} />
        )}
      </>
    );
  }

  return (
    <View style={styles.all}>
      {vakt.with_me && <WithMe ask={vakt.with_me} leader={leader} busy={busy} onPress={post} />}
      {vakt.moved && !request && (
        <View style={[styles.box, styles.good]}>
          <Text style={text.strong}>
            Du er flyttet til {vakt.skill_name}.{vakt.leaders.length ? ` Meld deg hos ${leader}.` : ""}
          </Text>
        </View>
      )}
      {body}
      {error ? <Text style={text.error}>{error}</Text> : null}
    </View>
  );
}

// A teammate wants to change spot with the viewer, who answers before the leader does.
function WithMe({
  ask,
  leader,
  busy,
  onPress,
}: {
  ask: NonNullable<FloorVakt["with_me"]>;
  leader: string;
  busy: boolean;
  onPress: (path: string, body: null) => void;
}) {
  if (ask.status === "approved") {
    return (
      <View style={[styles.box, styles.good]}>
        <Text style={text.strong}>Bytt plass med {ask.name}.</Text>
        <Text style={text.body}>Det er godkjent.{ask.spot ? ` ${ask.name} går til ${ask.spot}.` : ""}</Text>
        <Button label="Greit" variant="secondary" busy={busy} onPress={() => onPress(`${ask.id}/seen/`, null)} />
      </View>
    );
  }
  if (ask.status !== "mate") {
    return (
      <View style={[styles.box, styles.waiting]}>
        <Text style={text.body}>
          Du har sagt ja til å bytte plass med {ask.name}. Venter på {leader}.
        </Text>
      </View>
    );
  }
  return (
    <View style={styles.asked}>
      <Text style={text.strong}>{ask.name} vil bytte plass med deg</Text>
      {ask.spot ? <Text style={text.body}>Plassen det gjelder: {ask.spot}</Text> : null}
      <Button label="Ja, vi bytter" busy={busy} onPress={() => onPress(`${ask.id}/yes/`, null)} />
      <Button label="Nei, jeg blir" variant="secondary" disabled={busy} onPress={() => onPress(`${ask.id}/no/`, null)} />
    </View>
  );
}

const styles = StyleSheet.create({
  all: { gap: 8 },
  asked: { gap: 8, padding: 12, borderRadius: 14, borderWidth: 2, borderColor: theme.accent },
  box: { gap: 8, padding: 12, borderRadius: 14, backgroundColor: colors.cream100 },
  good: { backgroundColor: "#e3efe5" },
  waiting: { backgroundColor: "#f6ecd5" },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: {
    minHeight: 44,
    justifyContent: "center",
    paddingHorizontal: 16,
    borderRadius: 22,
    borderWidth: 1,
    borderColor: theme.border,
    backgroundColor: theme.surface,
  },
  chosen: { backgroundColor: theme.primary, borderColor: theme.primary },
  chosenText: { color: colors.cream50 },
  input: {
    minHeight: 44,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: 12,
    paddingHorizontal: 12,
    fontFamily: fonts.body,
    fontSize: 15,
    color: theme.text,
    backgroundColor: theme.surface,
  },
});

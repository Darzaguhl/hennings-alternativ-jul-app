import React, { useState } from "react";
import { StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { colors, fonts, theme } from "../constants/theme";
import { useAuth } from "../utils/AuthContext";
import { dayLabel, errorMessage, timeRange } from "../utils/format";
import { TAG_COLOURS } from "../utils/tagColours";
import type { FloorAsk, HelpAsk, LivePerson, LiveStation, LiveVakt } from "../utils/types";
import Avatar from "./Avatar";
import { Badge, Button, Card, text } from "./ui/kit";

const PRIORITY = { critical: 0, important: 1, reducible: 2 };

// A vakt that ends before it starts runs past midnight.
const started = ({ date, start_time }: LiveVakt["shift"]) => Date.now() >= new Date(`${date}T${start_time}`).getTime();

// One's own first, then the short ones, and among them the oppgaver the vakt depends on most.
const inOrder = (stations: LiveStation[]) =>
  [...stations].sort(
    (a, b) =>
      Number(b.mine) - Number(a.mine) ||
      Number(b.short > 0) - Number(a.short > 0) ||
      PRIORITY[a.priority] - PRIORITY[b.priority] ||
      a.rank - b.rank
  );

const standing = (vakt: LiveVakt) => {
  const { level, short, short_critical } = vakt.standing;
  if (level === "critical") return { label: `${short_critical} mangler kritisk`, tone: "critical" as const };
  if (level === "short") return { label: `${short} under minimum`, tone: "warning" as const };
  return vakt.stations.some((s) => s.min !== null)
    ? { label: "Minimum dekket", tone: "success" as const }
    : { label: "Minimum ikke satt", tone: "neutral" as const };
};

/**
 * «Bemanning nå»: every oppgave of the vakt that is running, the short ones on top, «Hent hjelp», and what the
 * volunteers have asked for (pause, another spot, another oppgave). The same figures as Live in the dashboard.
 */
export default function BemanningSection({
  eventId,
  vakter,
  reload,
  onMoved,
}: {
  eventId: number;
  vakter: LiveVakt[];
  reload: () => Promise<void>;
  onMoved: () => void;
}) {
  const { apiFetch } = useAuth();
  const [busy, setBusy] = useState(false);
  // Kept with its vakt: two can be running at once.
  const [error, setError] = useState({ shift: 0, message: "" });

  const post = async (shift: number, path: string, body: object | null, fallback: string) => {
    const fail = (message: string) => setError({ shift, message });
    setBusy(true);
    fail("");
    try {
      const response = await apiFetch(`/api/events/${eventId}/${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body ?? {}),
      });
      if (!response.ok) {
        fail(errorMessage(await response.json().catch(() => null), fallback));
        return false;
      }
      return true;
    } catch (err) {
      console.error(fallback, err);
      fail("Fikk ikke kontakt. Prøv igjen.");
      return false;
    } finally {
      await reload();
      setBusy(false);
    }
  };

  return (
    <>
      {vakter.map((vakt) => (
        <Vakt
          key={vakt.shift.id}
          vakt={vakt}
          busy={busy}
          error={error.shift === vakt.shift.id ? error.message : ""}
          onAsk={(slot, needed, note) =>
            post(vakt.shift.id, "help/", { slot, needed, note }, "Kunne ikke sende forespørselen.")
          }
          onSend={async (ask, userId) => {
            const path = `help/${ask.id}/send/`;
            if (await post(vakt.shift.id, path, { user_id: userId }, "Kunne ikke sende personen.")) onMoved();
          }}
          onClose={(ask) => post(vakt.shift.id, `help/${ask.id}/close/`, null, "Kunne ikke lukke forespørselen.")}
          onAnswer={async (ask, what) => {
            const path = `floor/${ask.id}/${what}/`;
            // A move shows elsewhere on the screen too.
            if ((await post(vakt.shift.id, path, null, "Kunne ikke svare.")) && ask.kind === "swap") onMoved();
          }}
          onPause={(person) =>
            person.pause_id
              ? post(vakt.shift.id, `floor/${person.pause_id}/end/`, null, "Kunne ikke avslutte pausen.")
              : post(vakt.shift.id, "floor/", { shift: vakt.shift.id, kind: "pause", user_id: person.id }, "Kunne ikke sette pause.")
          }
        />
      ))}
    </>
  );
}

function Vakt({
  vakt,
  busy,
  error,
  onAsk,
  onSend,
  onClose,
  onAnswer,
  onPause,
}: {
  vakt: LiveVakt;
  busy: boolean;
  error: string;
  onAsk: (slot: number, needed: number, note: string) => Promise<boolean>;
  onSend: (ask: HelpAsk, userId: number) => void;
  onClose: (ask: HelpAsk) => void;
  onAnswer: (ask: FloorAsk, what: "approve" | "later" | "deny") => void;
  onPause: (person: LivePerson) => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const now = started(vakt.shift);

  // Before the vakt starts nobody is there yet, so nothing counts as short.
  const stations = now ? inOrder(vakt.stations) : vakt.stations;
  // Those who run the event or the door get every oppgave. An oppgave leader without such a role gets the short
  // ones and their own; without minimums there is nothing to pick them out by.
  const picked = stations.filter((s) => (now && (s.short > 0 || s.asking)) || s.mine);
  const noMinimums = vakt.stations.every((s) => s.min === null);
  const shown = vakt.sees_all || showAll || (now && noMinimums) ? stations : picked;
  const hidden = stations.length - shown.length;
  const level = standing(vakt);

  return (
    <Card>
      <Text style={text.label}>{now ? "BEMANNING NÅ" : "NESTE VAKT"}</Text>
      <View style={styles.header}>
        <Text style={text.heading}>{vakt.shift.title}</Text>
        {now && <Badge label={level.label} tone={level.tone} />}
      </View>
      <Text style={text.muted}>
        {now ? "" : `${dayLabel(vakt.shift.date)} · `}
        {timeRange(vakt.shift.start_time, vakt.shift.end_time)}
      </Text>
      {vakt.sees_all && !vakt.staff ? (
        <Text style={text.muted}>Du ser alle oppgavene, og kan endre dem du leder.</Text>
      ) : null}
      {error ? <Text style={text.error}>{error}</Text> : null}

      {(vakt.requests ?? []).map((ask) => (
        <Request key={ask.id} ask={ask} stations={vakt.stations} busy={busy} onAnswer={onAnswer} />
      ))}

      {vakt.help.map((ask) => (
        <Help key={ask.id} ask={ask} vakt={vakt} busy={busy} onSend={onSend} onClose={onClose} />
      ))}

      {shown.map((station) => (
        <Station
          key={station.id}
          station={station}
          started={now}
          canAsk={now && (station.mine || vakt.staff)}
          expanded={open === station.id}
          onToggle={() => setOpen(open === station.id ? null : station.id)}
          busy={busy}
          onAsk={onAsk}
          onPause={station.mine || vakt.staff ? onPause : undefined}
        />
      ))}

      {(hidden > 0 || (showAll && !vakt.sees_all)) && (
        <TouchableOpacity accessibilityRole="button" onPress={() => setShowAll((v) => !v)} style={styles.more}>
          <Text style={styles.link}>{showAll ? "Vis færre" : `Vis alle oppgaver (${stations.length})`}</Text>
        </TouchableOpacity>
      )}
    </Card>
  );
}

function Station({
  station,
  started,
  canAsk,
  expanded,
  onToggle,
  busy,
  onAsk,
  onPause,
}: {
  station: LiveStation;
  started: boolean;
  canAsk: boolean;
  expanded: boolean;
  onToggle: () => void;
  busy: boolean;
  onAsk: (slot: number, needed: number, note: string) => Promise<boolean>;
  /** Set for someone who may put this oppgave's people on pause. */
  onPause?: (person: LivePerson) => void;
}) {
  const [asking, setAsking] = useState(false);
  const [needed, setNeeded] = useState(1);
  const [note, setNote] = useState("");
  const missing = station.planned - station.arrived;

  const start = () => {
    setNeeded(Math.max(station.short, 1));
    setAsking(true);
  };

  return (
    <View style={styles.row}>
      <TouchableOpacity accessibilityRole="button" accessibilityState={{ expanded }} onPress={onToggle} style={styles.group}>
        <View style={styles.line}>
          <View style={[styles.dot, { backgroundColor: TAG_COLOURS[station.color] ?? "transparent" }]} />
          <Text style={[text.strong, styles.name]}>{station.name}</Text>
          <Text style={styles.count}>
            {started
              ? `${station.on_station} på plass${station.resting ? ` · ${station.resting} pause` : ""}`
              : `${station.planned} planlagt`}
          </Text>
        </View>
        {started && (
          <View style={styles.badges}>
            {station.short > 0 && (
              <Badge label={`mangler ${station.short}`} tone={station.priority === "critical" ? "critical" : "warning"} />
            )}
            {missing > 0 && <Badge label={`${missing} ikke møtt`} tone="warning" />}
            {station.asking && <Badge label="Ber om hjelp" />}
          </View>
        )}
      </TouchableOpacity>

      {expanded && (
        <View style={styles.group}>
          {station.leaders.length > 0 && <Text style={text.muted}>Leder: {station.leaders.join(", ")}</Text>}
          {station.people?.map((p) => (
            <View key={p.id} style={styles.line}>
              <Avatar person={p} size={28} onlyPhoto />
              <Text style={[text.body, styles.name]}>{p.name}</Text>
              {started && (
                <Badge
                  label={p.pause_id ? "på pause" : p.on_station ? "på plass" : p.arrived ? "møtt" : "ikke møtt"}
                  tone={p.pause_id ? "warning" : p.on_station ? "success" : p.arrived ? "neutral" : "warning"}
                />
              )}
              {started && onPause && (p.pause_id || p.arrived || p.on_station) ? (
                <TouchableOpacity
                  accessibilityRole="button"
                  accessibilityLabel={p.pause_id ? `${p.name} er tilbake` : `Sett ${p.name} på pause`}
                  disabled={busy}
                  onPress={() => onPause(p)}
                  style={styles.send}
                >
                  <Text style={styles.sendText}>{p.pause_id ? "Tilbake" : "Pause"}</Text>
                </TouchableOpacity>
              ) : null}
            </View>
          ))}
          {station.people?.length === 0 && <Text style={text.muted}>Ingen plassert.</Text>}
        </View>
      )}

      {canAsk && !station.asking && !asking && (expanded || station.short > 0) && (
        <Button label="Hent hjelp" variant="secondary" onPress={start} />
      )}
      {canAsk && asking && !station.asking && (
        <View style={styles.form}>
          <View style={styles.line}>
            <Text style={[text.body, styles.name]}>Hvor mange trenger du?</Text>
            <Step label="−" name="Færre" onPress={() => setNeeded((n) => Math.max(n - 1, 1))} />
            <Text style={styles.number}>{needed}</Text>
            <Step label="+" name="Flere" onPress={() => setNeeded((n) => Math.min(n + 1, 50))} />
          </View>
          <TextInput
            style={styles.input}
            value={note}
            onChangeText={setNote}
            placeholder="Hva skjer? (valgfritt)"
            placeholderTextColor={colors.ink400}
            accessibilityLabel="Hva skjer?"
            maxLength={200}
          />
          <Button
            label="Be om hjelp"
            busy={busy}
            onPress={async () => {
              if (await onAsk(station.id, needed, note.trim())) {
                setAsking(false);
                setNote("");
              }
            }}
          />
          <Button label="Avbryt" variant="secondary" onPress={() => setAsking(false)} />
        </View>
      )}
    </View>
  );
}

const Step = ({ label, name, onPress }: { label: string; name: string; onPress: () => void }) => (
  <TouchableOpacity accessibilityRole="button" accessibilityLabel={name} onPress={onPress} style={styles.step}>
    <Text style={styles.stepText}>{label}</Text>
  </TouchableOpacity>
);

// «Pause», «Bytte plass» or «Bytte oppgave» from one of the people on the vakt, with what saying yes would do.
function Request({
  ask,
  stations,
  busy,
  onAnswer,
}: {
  ask: FloorAsk;
  stations: LiveStation[];
  busy: boolean;
  onAnswer: (ask: FloorAsk, what: "approve" | "later" | "deny") => void;
}) {
  const from = stations.find((s) => s.id === ask.slot);
  const to = stations.find((s) => s.id === ask.to_slot);
  const leaves = from && ask.counted ? from.on_station - 1 : null;
  const below = leaves !== null && from!.min !== null && leaves < from!.min;

  const change = (station: LiveStation, next: number) =>
    `${station.name} går fra ${station.on_station} til ${next}${station.min === null ? "" : ` · minst ${station.min}`}.`;

  const title =
    ask.kind === "pause"
      ? `${ask.name} ber om pause · 15 min`
      : ask.kind === "rotate"
        ? `${ask.name} vil bytte plass${ask.mate ? ` med ${ask.mate}` : ""}${from ? ` i ${from.name}` : ""}`
        : `${ask.name} vil bytte til ${to?.name ?? "en annen oppgave"}`;

  return (
    <View style={styles.help}>
      <View style={styles.line}>
        <Avatar person={ask} size={28} onlyPhoto />
        <Text style={[text.strong, styles.name]}>{title}</Text>
      </View>
      {ask.note ? <Text style={text.muted}>{ask.kind === "rotate" ? `Til: ${ask.note}` : `«${ask.note}»`}</Text> : null}
      {ask.mate ? (
        <Text style={text.muted}>
          {ask.status === "mate" ? `Venter på svar fra ${ask.mate}.` : `${ask.mate} har sagt ja.`}
        </Text>
      ) : null}
      {ask.kind !== "rotate" && leaves !== null ? (
        <Text style={below ? text.error : text.body}>
          {change(from!, leaves)}
          {to ? ` ${change(to, to.on_station + 1)}` : ""}
        </Text>
      ) : null}
      {ask.status === "later" && <Text style={text.muted}>Du har svart «vent litt».</Text>}
      {!ask.can_answer && <Text style={text.muted}>Oppgavelederen svarer på denne.</Text>}
      {ask.can_answer && ask.status !== "mate" && (
        <Button label={ask.kind === "swap" ? "Flytt" : "Ja"} busy={busy} onPress={() => onAnswer(ask, "approve")} />
      )}
      {ask.can_answer && ask.kind !== "swap" && ask.status === "waiting" && (
        <Button label="Vent litt" variant="secondary" disabled={busy} onPress={() => onAnswer(ask, "later")} />
      )}
      {ask.can_answer && ask.kind !== "pause" && (
        <Button label="Nei, bli" variant="secondary" disabled={busy} onPress={() => onAnswer(ask, "deny")} />
      )}
    </View>
  );
}

// One open request: who could be spared, and a way to send them. Eier, admin and koordinator send anyone who is
// there, and those still waiting; others send the people on the oppgaver they lead.
function Help({
  ask,
  vakt,
  busy,
  onSend,
  onClose,
}: {
  ask: HelpAsk;
  vakt: LiveVakt;
  busy: boolean;
  onSend: (ask: HelpAsk, userId: number) => void;
  onClose: (ask: HelpAsk) => void;
}) {
  const [open, setOpen] = useState(false);
  // Sending someone moves them and tells them, so it takes two taps.
  const [chosen, setChosen] = useState<number | null>(null);

  const groups = [
    { key: "venter", title: "Møtt, uten oppgave", people: vakt.staff ? vakt.unplaced_arrived : [] },
    ...ask.suggestions.stations.map((s) => {
      const from = vakt.stations.find((x) => x.id === s.id);
      return {
        key: `${s.id}`,
        title: s.below_minimum ? `${s.name} · tar fra minimum` : s.name,
        people: vakt.staff || from?.mine ? (from?.people ?? []).filter((p) => p.on_station) : [],
      };
    }),
  ].filter((g) => g.people.length > 0);

  const from = [
    ...(ask.suggestions.waiting > 0 ? [`${ask.suggestions.waiting} som venter uten oppgave`] : []),
    ...ask.suggestions.stations.map(
      (s) => `${s.name} (${s.below_minimum ? "går under minimum" : `${s.spare} over minimum`})`
    ),
  ];

  return (
    <View style={styles.help}>
      <Text style={text.strong}>
        {ask.name} trenger {ask.left} til
      </Text>
      <Text style={text.muted}>
        {ask.by ? `Bedt om av ${ask.by}` : "Bedt om"}
        {ask.note ? ` · «${ask.note}»` : ""}
        {ask.sent > 0 ? ` · ${ask.sent} av ${ask.needed} sendt` : ""}
      </Text>
      <Text style={text.body}>{from.length ? `Kan hjelpe: ${from.join(" · ")}` : "Ingen kan avvære folk akkurat nå."}</Text>

      {groups.length > 0 && (
        <Button label={open ? "Skjul" : "Send noen"} onPress={() => setOpen((v) => !v)} />
      )}
      {open &&
        groups.map((g) => (
          <View key={g.key} style={styles.group}>
            <Text style={text.label}>{g.title.toUpperCase()}</Text>
            {g.people.map((p) => (
              <View key={p.id} style={styles.line}>
                <Avatar person={p} size={28} onlyPhoto />
                <Text style={[text.body, styles.name]}>{p.name}</Text>
                <TouchableOpacity
                  accessibilityRole="button"
                  disabled={busy}
                  onPress={() => (chosen === p.id ? onSend(ask, p.id) : setChosen(p.id))}
                  style={[styles.send, chosen === p.id && styles.sendSure]}
                >
                  <Text style={[styles.sendText, chosen === p.id && styles.sendSureText]}>
                    {chosen === p.id ? "Bekreft" : "Send"}
                  </Text>
                </TouchableOpacity>
              </View>
            ))}
          </View>
        ))}

      {(ask.mine || vakt.staff) && (
        <Button label="Lukk forespørselen" variant="secondary" busy={busy} onPress={() => onClose(ask)} />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  header: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 8 },
  row: { borderTopWidth: 1, borderTopColor: theme.border, paddingTop: 10, gap: 8 },
  group: { gap: 6 },
  line: { flexDirection: "row", alignItems: "center", gap: 8 },
  name: { flex: 1 },
  dot: { width: 12, height: 12, borderRadius: 6, borderWidth: 1, borderColor: theme.border },
  count: { fontSize: 15, fontFamily: fonts.bodySemiBold, color: theme.text },
  badges: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  more: { paddingVertical: 8, alignItems: "center" },
  link: { fontSize: 14, fontFamily: fonts.bodySemiBold, color: theme.primary },
  form: { gap: 10, backgroundColor: colors.cream50, borderRadius: 14, padding: 12 },
  step: {
    width: 40,
    height: 40,
    borderRadius: 20,
    borderWidth: 1,
    borderColor: theme.border,
    backgroundColor: theme.surface,
    alignItems: "center",
    justifyContent: "center",
  },
  stepText: { fontSize: 20, fontFamily: fonts.bodySemiBold, color: theme.primaryDark },
  number: { minWidth: 28, textAlign: "center", fontSize: 18, fontFamily: fonts.bodySemiBold, color: theme.text },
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
  help: { gap: 8, borderWidth: 2, borderColor: theme.accent, borderRadius: 14, padding: 12 },
  send: {
    paddingHorizontal: 14,
    paddingVertical: 9,
    borderRadius: 999,
    borderWidth: 1,
    borderColor: theme.border,
    backgroundColor: theme.surface,
  },
  sendSure: { backgroundColor: theme.primary, borderColor: theme.primary },
  sendText: { fontSize: 14, fontFamily: fonts.bodySemiBold, color: theme.text },
  sendSureText: { color: colors.cream50 },
});

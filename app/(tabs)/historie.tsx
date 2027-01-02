import { useFocusEffect } from "expo-router";
import React, { useCallback, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import { Badge, Card, Screen, text } from "../../components/ui/kit";
import { colors, fonts, theme } from "../../constants/theme";
import { dayLabel, timeRange } from "../../utils/format";
import type { History } from "../../utils/types";
import { useAuth } from "../../utils/AuthContext";

// «Julene dine»: the vakter one has turned up to, and what that has earned. Only one's own, with no ranking.
export default function HistoryScreen() {
  const { apiFetch } = useAuth();
  const [history, setHistory] = useState<History | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const response = await apiFetch("/api/users/me/history/");
      if (!response.ok) throw new Error(`history ${response.status}`);
      setHistory(await response.json());
      setError(null);
    } catch (err) {
      console.error("Error loading the history", err);
      setError("Kunne ikke laste julene dine. Dra ned for å prøve igjen.");
    }
  }, [apiFetch]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  // The hard one on top, then what is earned, then what is closest.
  const achievements = [...(history?.achievements ?? [])].sort(
    (a, b) =>
      Number(b.rare) - Number(a.rare) ||
      Number(!!b.earned_on) - Number(!!a.earned_on) ||
      b.progress / b.goal - a.progress / a.goal
  );
  const totals = history?.totals;

  return (
    <Screen back title="Julene dine" onRefresh={load}>
      {error ? <Text style={text.error}>{error}</Text> : null}
      {!history && !error ? <ActivityIndicator color={theme.primary} /> : null}
      {totals && !totals.vakter ? (
        <Card>
          <Text style={text.body}>Her samles vaktene du har møtt på. Den første kommer etter at du har sjekket inn.</Text>
        </Card>
      ) : null}
      {totals?.vakter ? (
        <Card>
          <Text style={text.label}>DETTE HAR DU GJORT</Text>
          <View style={styles.stats}>
            <Stat value={totals.vakter} label={totals.vakter === 1 ? "vakt" : "vakter"} />
            <Stat value={totals.days} label={totals.days === 1 ? "dag" : "dager"} />
            <Stat value={totals.hours} label={totals.hours === 1 ? "time" : "timer"} />
            <Stat value={totals.juler} label={totals.juler === 1 ? "jul" : "juler"} />
          </View>
          {totals.oppgaver.map((o) => (
            <View key={o.name} style={styles.line}>
              <Text style={text.body}>{o.name}</Text>
              <Text style={text.strong}>{vaktCount(o.count)}</Text>
            </View>
          ))}
          {totals.tasks_done ? (
            <Text style={text.body}>
              {totals.tasks_done} {totals.tasks_done === 1 ? "punkt" : "punkter"} huket av i arbeidspakkene
            </Text>
          ) : null}
          {totals.drive_stops ? (
            <Text style={text.body}>
              {totals.drive_stops} stopp fullført på kjøreliste
            </Text>
          ) : null}
          <Text style={text.muted}>Timene er regnet etter vaktplanen.</Text>
        </Card>
      ) : null}
      {achievements.map((a) => (
        <Card key={a.key} style={[a.earned_on ? styles.earned : styles.open, a.rare ? styles.rare : null]}>
          <View style={styles.line}>
            <Text style={[text.heading, styles.title]}>{a.title}</Text>
            <Badge
              tone={a.earned_on ? "success" : "neutral"}
              label={a.earned_on ? `Oppnådd ${a.earned_on.slice(0, 4)}` : a.goal > 1 ? `${a.progress} av ${a.goal}` : "Ikke ennå"}
            />
          </View>
          {a.rare ? <Text style={text.label}>DEN VANSKELIGSTE</Text> : null}
          <Text style={text.muted}>{a.description}</Text>
          {!a.earned_on && a.goal > 1 ? (
            <View style={styles.track} accessibilityElementsHidden>
              <View style={[styles.fill, { width: `${(100 * a.progress) / a.goal}%` }]} />
            </View>
          ) : null}
        </Card>
      ))}
      {history?.years.map((year) => (
        <Card key={year.year}>
          <Text style={text.label}>{year.year}</Text>
          <Text style={text.strong}>
            {vaktCount(year.vakter.length)} · {year.days} {year.days === 1 ? "dag" : "dager"} · {year.hours}{" "}
            {year.hours === 1 ? "time" : "timer"}
          </Text>
          {year.oppgaver.length ? (
            <Text style={text.muted}>{year.oppgaver.map((o) => `${o.name} ${o.count}`).join(" · ")}</Text>
          ) : null}
          {year.vakter.map((v) => (
            <View key={`${v.date}-${v.shift_title}`} style={styles.vakt}>
              <Text style={text.strong}>{v.shift_title}</Text>
              <Text style={text.muted}>
                {dayLabel(v.date)}
                {v.start_time && v.end_time ? ` · ${timeRange(v.start_time, v.end_time)}` : ""}
                {v.oppgave ? ` · ${v.oppgave}` : ""}
              </Text>
            </View>
          ))}
        </Card>
      ))}
    </Screen>
  );
}

const vaktCount = (n: number) => `${n} ${n === 1 ? "vakt" : "vakter"}`;

function Stat({ value, label }: { value: number; label: string }) {
  return (
    <View style={styles.stat} accessible accessibilityLabel={`${value} ${label}`}>
      <Text style={styles.statValue}>{value}</Text>
      <Text style={text.muted}>{label}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  line: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 8 },
  title: { flex: 1 },
  stats: { flexDirection: "row", justifyContent: "space-between", gap: 8 },
  stat: { flex: 1, alignItems: "center" },
  statValue: { fontSize: 26, fontFamily: fonts.displayBold, color: theme.primaryDark },
  vakt: { borderTopWidth: 1, borderTopColor: theme.border, paddingTop: 8 },
  rare: { borderColor: colors.gold600, borderWidth: 2, borderStyle: "solid", backgroundColor: colors.cream100 },
  earned: { borderColor: theme.accentLight, borderWidth: 2 },
  open: { borderStyle: "dashed" },
  track: { height: 6, borderRadius: 3, backgroundColor: colors.cream200, overflow: "hidden" },
  fill: { height: 6, backgroundColor: theme.primary },
});

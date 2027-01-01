import { useFocusEffect } from "expo-router";
import React, { useCallback, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import { Badge, Card, Screen, text } from "../../components/ui/kit";
import { colors, theme } from "../../constants/theme";
import { dayLabel } from "../../utils/format";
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

  // What is earned first, then what is closest.
  const achievements = [...(history?.achievements ?? [])].sort(
    (a, b) => Number(!!b.earned_on) - Number(!!a.earned_on) || b.progress / b.goal - a.progress / a.goal
  );
  const vakter = history?.totals.vakter ?? 0;
  const juler = history?.totals.juler ?? 0;

  return (
    <Screen back title="Julene dine" onRefresh={load}>
      {error ? <Text style={text.error}>{error}</Text> : null}
      {!history && !error ? <ActivityIndicator color={theme.primary} /> : null}
      {history ? (
        <Card>
          <Text style={text.body}>
            {vakter
              ? `${vakter} ${vakter === 1 ? "vakt" : "vakter"} over ${juler} ${juler === 1 ? "jul" : "juler"}.`
              : "Her samles vaktene du har møtt på. Den første kommer etter at du har sjekket inn."}
          </Text>
        </Card>
      ) : null}
      {achievements.map((a) => (
        <Card key={a.key} style={a.earned_on ? styles.earned : styles.open}>
          <View style={styles.line}>
            <Text style={text.heading}>{a.title}</Text>
            <Badge
              tone={a.earned_on ? "success" : "neutral"}
              label={a.earned_on ? `Oppnådd ${a.earned_on.slice(0, 4)}` : a.goal > 1 ? `${a.progress} av ${a.goal}` : "Ikke ennå"}
            />
          </View>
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
          {year.vakter.map((v) => (
            <View key={`${v.date}-${v.shift_title}`}>
              <Text style={text.strong}>{v.shift_title}</Text>
              <Text style={text.muted}>
                {dayLabel(v.date)}
                {v.oppgave ? ` · ${v.oppgave}` : ""}
              </Text>
            </View>
          ))}
        </Card>
      ))}
    </Screen>
  );
}

const styles = StyleSheet.create({
  line: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 8 },
  earned: { borderColor: theme.accentLight, borderWidth: 2 },
  open: { borderStyle: "dashed" },
  track: { height: 6, borderRadius: 3, backgroundColor: colors.cream200, overflow: "hidden" },
  fill: { height: 6, backgroundColor: theme.primary },
});

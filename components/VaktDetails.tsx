import { Ionicons } from "@expo/vector-icons";
import React, { useState } from "react";
import { StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { colors, theme } from "../constants/theme";
import { colourName, TAG_COLOURS } from "../utils/tagColours";
import { text } from "./ui/kit";

// What «Min side» on the website also shows about a vakt: the name tag colour, the meal break and how to do the
// oppgave.
export default function VaktDetails({
  color,
  mealStart,
  mealEnd,
  mealNote,
  instructions,
}: {
  color?: string;
  mealStart?: string | null;
  mealEnd?: string | null;
  mealNote?: string;
  instructions?: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <View style={styles.wrap}>
      {color && TAG_COLOURS[color] ? (
        <View style={styles.line}>
          <View style={[styles.dot, { backgroundColor: TAG_COLOURS[color] }]} />
          <Text style={text.muted}>{colourName(color)}</Text>
        </View>
      ) : null}
      {mealStart ? (
        <Text style={text.muted}>
          Matpause {mealStart.slice(0, 5)}
          {mealEnd ? `–${mealEnd.slice(0, 5)}` : ""}
          {mealNote ? ` · ${mealNote}` : ""}
        </Text>
      ) : null}
      {instructions ? (
        <>
          <TouchableOpacity
            accessibilityRole="button"
            accessibilityState={{ expanded: open }}
            onPress={() => setOpen((value) => !value)}
            style={styles.line}
          >
            <Ionicons name={open ? "chevron-down" : "chevron-forward"} size={16} color={theme.primary} />
            <Text style={[text.strong, styles.toggle]}>Slik gjør du oppgaven</Text>
          </TouchableOpacity>
          {open ? <Text style={text.body}>{instructions}</Text> : null}
        </>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { gap: 4 },
  line: { flexDirection: "row", alignItems: "center", gap: 6, paddingVertical: 2 },
  dot: { width: 14, height: 14, borderRadius: 7, borderWidth: 1, borderColor: colors.ink600 },
  toggle: { color: theme.primary, fontSize: 14 },
});

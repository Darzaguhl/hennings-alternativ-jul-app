import React from "react";
import { Image, Modal, StyleSheet, Text, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { colors, fonts, theme } from "../constants/theme";
import { initials } from "../utils/format";
import { colourName, TAG_COLOURS } from "../utils/tagColours";
import { Button } from "./ui/kit";

export interface CardVakt {
  label: string;
  oppgave: string;
  detail: string;
  color?: string;
}

// The volunteer's card, to hold up: who they are, what they are doing today and the colour of their name tag. It
// is a help to find one's way, not proof of anything.
export default function VolunteerCard({
  visible,
  onClose,
  user,
  role,
  eventTitle,
  vakt,
}: {
  visible: boolean;
  onClose: () => void;
  user: { first_name?: string; last_name?: string; email?: string; photo?: string | null } | null;
  role: string;
  eventTitle: string;
  vakt: CardVakt | null;
}) {
  const hex = vakt?.color ? TAG_COLOURS[vakt.color] : undefined;
  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <SafeAreaView style={styles.screen}>
        <View style={styles.card}>
          <Text style={styles.event}>{eventTitle.toUpperCase()}</Text>
          {user?.photo ? (
            <Image source={{ uri: user.photo }} style={styles.photo} />
          ) : (
            <View style={[styles.photo, styles.noPhoto]}>
              <Text style={styles.initials}>{initials(user)}</Text>
            </View>
          )}
          <Text style={styles.name}>{`${user?.first_name ?? ""} ${user?.last_name ?? ""}`.trim() || user?.email}</Text>
          <Text style={styles.role}>{role}</Text>
          {vakt ? (
            <View style={styles.vakt}>
              <Text style={styles.label}>{vakt.label}</Text>
              <Text style={styles.oppgave}>{vakt.oppgave}</Text>
              <Text style={styles.detail}>{vakt.detail}</Text>
            </View>
          ) : null}
          {hex ? (
            <View style={[styles.band, { backgroundColor: hex }]}>
              <Text style={[styles.bandText, ["hvit", "gul", "lyseblå", "rosa"].includes(vakt!.color!) && styles.bandDark]}>
                {colourName(vakt!.color!)}
              </Text>
            </View>
          ) : (
            <View style={styles.noBand} />
          )}
        </View>
        <Button label="Lukk" variant="secondary" onPress={onClose} />
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: theme.primaryDark, justifyContent: "center", padding: 24, gap: 16 },
  card: { backgroundColor: colors.cream50, borderRadius: 24, alignItems: "center", overflow: "hidden", paddingTop: 24, gap: 6 },
  event: { fontSize: 12, fontFamily: fonts.bodySemiBold, color: theme.textMuted, letterSpacing: 0.8 },
  photo: { width: 120, height: 120, borderRadius: 60, marginTop: 8 },
  noPhoto: { backgroundColor: theme.primary, alignItems: "center", justifyContent: "center" },
  initials: { fontSize: 40, fontFamily: fonts.bodySemiBold, color: colors.cream50 },
  name: { fontSize: 30, fontFamily: fonts.displayBold, color: theme.primaryDark, textAlign: "center", paddingHorizontal: 16 },
  role: { fontSize: 16, fontFamily: fonts.bodySemiBold, color: theme.accent },
  vakt: { alignItems: "center", gap: 2, marginTop: 14, paddingHorizontal: 16 },
  label: { fontSize: 12, fontFamily: fonts.bodySemiBold, color: colors.ink400, letterSpacing: 0.8 },
  oppgave: { fontSize: 26, fontFamily: fonts.display, color: theme.text, textAlign: "center" },
  detail: { fontSize: 15, fontFamily: fonts.body, color: theme.textMuted, textAlign: "center" },
  band: { alignSelf: "stretch", alignItems: "center", paddingVertical: 18, marginTop: 18, borderTopWidth: 1, borderColor: theme.border },
  bandText: { fontSize: 18, fontFamily: fonts.bodySemiBold, color: colors.white },
  bandDark: { color: colors.ink900 },
  noBand: { height: 18 },
});

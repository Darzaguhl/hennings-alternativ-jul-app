import * as LocalAuthentication from "expo-local-authentication";
import { useKeepAwake } from "expo-keep-awake";
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  AppState,
  Modal,
  StatusBar,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import QRCode from "react-native-qrcode-svg";
import { useAuth } from "../utils/AuthContext";
import { colors, theme } from "../constants/theme";
import { Button } from "./ui/kit";

// The code on show, fetched again each time it is about to change.
function Code({ eventId, size }: { eventId: number; size: number }) {
  const { apiFetch } = useAuth();
  const [code, setCode] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [rotates, setRotates] = useState(true);
  const [renewing, setRenewing] = useState(false);
  // Bumped to draw a fresh code at once (after «Lag ny kode»).
  const [round, setRound] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const response = await apiFetch(`/api/events/${eventId}/checkin-code/`);
        if (!response.ok) throw new Error("code failed");
        const body = await response.json();
        if (cancelled) return;
        setCode(body.code);
        setRotates(body.rotates !== false);
        setFailed(false);
        // A fixed code never runs out, but a new one made elsewhere is picked up now and then.
        timer = setTimeout(load, body.expires_in == null ? 60_000 : (body.expires_in + 1) * 1000);
      } catch {
        if (cancelled) return;
        setFailed(true);
        timer = setTimeout(load, 5000);
      }
    };
    load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [apiFetch, eventId, round]);

  const make = async () => {
    setRenewing(true);
    try {
      const response = await apiFetch(`/api/events/${eventId}/checkin-code/refresh/`, { method: "POST" });
      if (!response.ok) throw new Error("refresh failed");
      setRound((n) => n + 1);
    } catch {
      Alert.alert("Feil", "Kunne ikke lage en ny kode.");
    } finally {
      setRenewing(false);
    }
  };

  const renew = () => {
    if (rotates) {
      make();
      return;
    }
    Alert.alert("Lage en ny kode?", "Den gamle slutter å virke med en gang, og en utskrift må byttes ut.", [
      { text: "Avbryt", style: "cancel" },
      { text: "Lag ny kode", onPress: make },
    ]);
  };

  if (!code) {
    return failed ? <Text style={styles.error}>Kunne ikke hente koden.</Text> : <ActivityIndicator color="#fff" />;
  }
  return (
    <>
      <View style={styles.qrWrapper}>
        <QRCode value={code} size={size} color={theme.primaryDark} />
      </View>
      {failed ? <Text style={styles.error}>Kunne ikke hente en ny kode. Prøver igjen …</Text> : null}
      <Button label="Lag ny kode" variant="secondary" busy={renewing} onPress={renew} />
    </>
  );
}

// The code, full screen, for a phone or tablet held up at the entrance. The screen stays on while it
// is showing. Because a staff member's phone left like this is still signed in, going to the
// background locks it: coming back needs the phone's own unlock (Face ID, fingerprint or passcode).
// Prefer a screen link (Innsjekk in the dashboard) on a wall tablet, which isn't signed in at all.
export default function DoorCodeScreen({
  eventId,
  visible,
  onClose,
}: {
  eventId: number;
  visible: boolean;
  onClose: () => void;
}) {
  return (
    <Modal visible={visible} animationType="fade" presentationStyle="fullScreen" onRequestClose={onClose}>
      {visible ? <Inner eventId={eventId} onClose={onClose} /> : null}
    </Modal>
  );
}

function Inner({ eventId, onClose }: { eventId: number; onClose: () => void }) {
  useKeepAwake();
  const { width, height } = useWindowDimensions();
  const size = Math.max(Math.min(width - 96, height * 0.5), 180);
  const [locked, setLocked] = useState(false);
  // The unlock prompt itself makes the app inactive for a moment; that must not lock it again.
  const unlocking = useRef(false);

  useEffect(() => {
    const sub = AppState.addEventListener("change", (state) => {
      if (state === "background" && !unlocking.current) setLocked(true);
    });
    return () => sub.remove();
  }, []);

  const unlock = useCallback(async () => {
    unlocking.current = true;
    try {
      const [hardware, enrolled] = await Promise.all([
        LocalAuthentication.hasHardwareAsync(),
        LocalAuthentication.isEnrolledAsync(),
      ]);
      if (!hardware || !enrolled) {
        // Nothing to check against: don't show the code, and say why.
        onClose();
        Alert.alert("Skjermlås mangler", "Sett opp skjermlås på telefonen for å vise koden her.");
        return;
      }
      const result = await LocalAuthentication.authenticateAsync({
        promptMessage: "Lås opp innsjekkingskoden",
        cancelLabel: "Avbryt",
      });
      if (result.success) setLocked(false);
    } catch {
      // Stay locked.
    } finally {
      unlocking.current = false;
    }
  }, [onClose]);

  // Ask straight away when the app comes back.
  useEffect(() => {
    if (locked) unlock();
  }, [locked, unlock]);

  return (
    <SafeAreaView style={styles.screen}>
      <StatusBar hidden />
      {locked ? (
        <View style={styles.center}>
          <Text style={styles.title}>Låst</Text>
          <Text style={styles.sub}>Lås opp telefonen for å vise innsjekkingskoden igjen.</Text>
          <Button label="Lås opp" onPress={unlock} />
          <Button label="Lukk" variant="secondary" onPress={onClose} />
        </View>
      ) : (
        <View style={styles.center}>
          <Text style={styles.title}>Sjekk inn</Text>
          <Text style={styles.sub}>Skann koden med appen</Text>
          <Code eventId={eventId} size={size} />
          <Button label="Lukk" variant="secondary" onPress={onClose} />
        </View>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.green700 },
  center: { flex: 1, alignItems: "center", justifyContent: "center", gap: 16, padding: 24 },
  title: { fontSize: 40, fontWeight: "700", color: "#fff", textAlign: "center" },
  sub: { fontSize: 18, color: "#e8f0ea", textAlign: "center" },
  qrWrapper: { padding: 16, backgroundColor: "#fff", borderRadius: 16 },
  error: { fontSize: 15, color: "#fcd34d", textAlign: "center" },
});

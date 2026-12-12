import { useCallback, useEffect, useState } from "react";
import { CameraType, CameraView, useCameraPermissions } from "expo-camera";
import { useRouter } from "expo-router";
import {
  ActivityIndicator,
  Alert,
  Modal,
  SafeAreaView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from "react-native";
import QRCode from "react-native-qrcode-svg";
import { theme } from "../constants/theme";
import { useAuth } from "../app/AuthContext";
import { clock, errorMessage } from "../utils/format";
import type { Shift } from "../utils/types";
import { Badge, Button, Card, text } from "./ui/kit";

type CheckinStatus = "assigned" | "already_assigned" | "pending_pool";

interface CheckinResult {
  status: CheckinStatus;
  shift?: Shift;
  candidates?: { id: number; oppgave_slot: { shift_title: string; skill_name: string } }[];
}

const describeResult = (result: CheckinResult) => {
  if (result.status === "assigned") return `Sjekket inn og tildelt ${result.shift?.title ?? "en vakt"}.`;
  if (result.status === "already_assigned") return `Allerede sjekket inn og tildelt ${result.shift?.title ?? "en vakt"}.`;
  return `Sjekket inn${result.shift ? ` til ${result.shift.title}` : ""}. Venter i poolen på en oppgave.`;
};

// "self": a volunteer checking themselves in (the I dag screen).
// "staff": showing the event code or scanning volunteers (the Drift screen).
export default function CheckinSection({
  mode,
  eventId,
  eventCode,
  checkinMode,
  checkedInAt,
  vakt,
  onResolved,
}: {
  mode: "self" | "staff";
  eventId: number;
  eventCode?: string;
  checkinMode: "personal_qr" | "event_qr";
  checkedInAt?: string | null;
  /** The vakt the check-in is for, when the viewer has one now. */
  vakt?: string;
  onResolved?: () => void;
}) {
  const { apiFetch } = useAuth();
  const router = useRouter();

  const [displayModalVisible, setDisplayModalVisible] = useState(false);
  const [scanModalVisible, setScanModalVisible] = useState(false);
  const [scanPurpose, setScanPurpose] = useState<"self" | "attendee">("attendee");
  const [permission, requestPermission] = useCameraPermissions();
  const [facing, setFacing] = useState<CameraType>("back");
  const [scanLoading, setScanLoading] = useState(false);
  const [scanResult, setScanResult] = useState<CheckinResult | null>(null);
  const [lastScannedCode, setLastScannedCode] = useState<string | null>(null);

  useEffect(() => {
    if (!scanModalVisible) return;
    if (!permission) {
      requestPermission();
      return;
    }
    if (!permission.granted && permission.canAskAgain) {
      requestPermission();
    }
  }, [scanModalVisible, permission, requestPermission]);

  const resetScanState = useCallback(() => {
    setScanResult(null);
    setLastScannedCode(null);
    setScanLoading(false);
  }, []);

  const openScanModal = useCallback(
    (purpose: "self" | "attendee") => {
      resetScanState();
      setScanPurpose(purpose);
      setScanModalVisible(true);
    },
    [resetScanState]
  );

  const closeScanModal = useCallback(() => {
    setScanModalVisible(false);
    resetScanState();
  }, [resetScanState]);

  const performSelfCheckin = useCallback(async () => {
    const response = await apiFetch(`/api/events/${eventId}/self-checkin/`, { method: "POST" });
    const body = await response.json().catch(() => ({}));
    if (!response.ok && response.status !== 202) {
      throw new Error(errorMessage(body, "Kunne ikke sjekke inn."));
    }
    return body as CheckinResult;
  }, [apiFetch, eventId]);

  const performAttendeeCheckin = useCallback(
    async (code: string) => {
      const response = await apiFetch(`/api/events/${eventId}/checkin/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_code: code }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok && response.status !== 202) {
        throw new Error(errorMessage(body, "Kunne ikke lese QR-koden."));
      }
      return body as CheckinResult;
    },
    [apiFetch, eventId]
  );

  const handleBarCodeScanned = useCallback(
    async ({ data }: { data: string }) => {
      if (!scanModalVisible || scanLoading) return;
      const trimmed = data?.trim();
      if (!trimmed || trimmed === lastScannedCode) return;

      if (scanPurpose === "self" && eventCode && trimmed !== eventCode) {
        setLastScannedCode(trimmed);
        Alert.alert("Feil kode", "Dette er ikke innsjekkingskoden for arrangementet. Spør en ansvarlig hvor den henger.");
        return;
      }

      setScanLoading(true);
      setLastScannedCode(trimmed);
      try {
        const result = scanPurpose === "self" ? await performSelfCheckin() : await performAttendeeCheckin(trimmed);
        setScanResult(result);
        onResolved?.();
      } catch (err: any) {
        console.error("Error processing check-in scan", err);
        Alert.alert("Feil", err?.message ?? "Kunne ikke behandle QR-koden.");
      } finally {
        setScanLoading(false);
      }
    },
    [eventCode, lastScannedCode, onResolved, performAttendeeCheckin, performSelfCheckin, scanLoading, scanModalVisible, scanPurpose]
  );

  const scanModal = (
    <Modal visible={scanModalVisible} animationType="slide" onRequestClose={closeScanModal}>
      <SafeAreaView style={styles.scanSafeArea}>
        <View style={styles.scanHeader}>
          <TouchableOpacity onPress={closeScanModal} style={styles.scanHeaderButton}>
            <Text style={styles.scanHeaderButtonText}>Lukk</Text>
          </TouchableOpacity>
          <Text style={styles.scanHeaderTitle}>Sjekk inn</Text>
          <TouchableOpacity
            onPress={() => setFacing((current) => (current === "back" ? "front" : "back"))}
            style={styles.scanHeaderButton}
          >
            <Text style={styles.scanHeaderButtonText}>Snu</Text>
          </TouchableOpacity>
        </View>

        {permission?.granted ? (
          <CameraView style={styles.camera} facing={facing} onBarcodeScanned={handleBarCodeScanned} />
        ) : (
          <View style={styles.centered}>
            <Text style={styles.helperText}>Appen trenger tilgang til kameraet for å skanne QR-koder.</Text>
          </View>
        )}

        <View style={styles.scanResultArea}>
          {scanLoading && <ActivityIndicator />}
          {scanResult && (
            <>
              <Text style={styles.resultText}>{describeResult(scanResult)}</Text>
              {scanResult.status === "pending_pool" && scanResult.candidates?.length ? (
                <Text style={styles.helperText}>
                  Påmeldt:{" "}
                  {scanResult.candidates.map((c) => `${c.oppgave_slot.shift_title} – ${c.oppgave_slot.skill_name}`).join(", ")}
                </Text>
              ) : null}
              <TouchableOpacity onPress={resetScanState} style={styles.scanAgainButton}>
                <Text style={styles.scanAgainButtonText}>Skann neste</Text>
              </TouchableOpacity>
            </>
          )}
        </View>
      </SafeAreaView>
    </Modal>
  );

  const codeModal = eventCode ? (
    <Modal
      visible={displayModalVisible}
      animationType="slide"
      transparent
      onRequestClose={() => setDisplayModalVisible(false)}
    >
      <View style={styles.displayOverlay}>
        <View style={styles.displayCard}>
          <Text style={text.heading}>Vis denne til de frivillige</Text>
          <View style={styles.displayQrWrapper}>
            <QRCode value={eventCode} size={220} color={theme.primaryDark} />
          </View>
          <Text style={text.muted}>Heng den ved inngangen. De skanner den med appen og sjekker inn selv.</Text>
          <Button label="Ferdig" onPress={() => setDisplayModalVisible(false)} />
        </View>
      </View>
    </Modal>
  ) : null;

  if (mode === "staff") {
    return (
      <Card>
        <Text style={text.label}>INNSJEKK</Text>
        {checkinMode === "event_qr" ? (
          <>
            <Text style={text.muted}>De frivillige skanner arrangementets kode selv.</Text>
            {eventCode && <Button label="Vis innsjekkingskoden" onPress={() => setDisplayModalVisible(true)} />}
            {codeModal}
          </>
        ) : (
          <>
            <Text style={text.muted}>Skann den personlige QR-koden til den som kommer.</Text>
            <Button label="Skann QR-kode" onPress={() => openScanModal("attendee")} />
            {scanModal}
          </>
        )}
      </Card>
    );
  }

  return (
    <Card>
      <Text style={text.label}>INNSJEKK</Text>
      {checkedInAt ? (
        <Badge tone="success" label={`Sjekket inn${vakt ? ` til ${vakt}` : ""} kl. ${clock(checkedInAt)}`} />
      ) : (
        <>
          <Text style={text.strong}>Ikke sjekket inn{vakt ? ` til ${vakt}` : ""}</Text>
          {checkinMode === "event_qr" ? (
            <>
              <Text style={text.muted}>Skann koden ved inngangen når du kommer.</Text>
              <Button label="Skann for å sjekke inn" onPress={() => openScanModal("self")} />
              {scanModal}
            </>
          ) : (
            <>
              <Text style={text.muted}>Vis QR-koden din til en ansvarlig når du kommer.</Text>
              <Button label="Vis min QR-kode" onPress={() => router.push("/qrcode")} />
            </>
          )}
        </>
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  helperText: { fontSize: 13, color: "#64748b" },
  displayOverlay: { flex: 1, backgroundColor: "rgba(0,0,0,0.5)", justifyContent: "center", padding: 24 },
  displayCard: { backgroundColor: "#fff", borderRadius: 16, padding: 24, alignItems: "center", gap: 14 },
  displayQrWrapper: { padding: 16, backgroundColor: "#fff", borderRadius: 12, borderWidth: 1, borderColor: "#e2e8f0" },
  resultText: { fontSize: 14, color: "#0f172a", fontWeight: "600" },
  scanSafeArea: { flex: 1, backgroundColor: "#000" },
  scanHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingHorizontal: 16,
    paddingVertical: 12,
  },
  scanHeaderButton: { padding: 8 },
  scanHeaderButtonText: { color: "#fff", fontWeight: "600" },
  scanHeaderTitle: { color: "#fff", fontWeight: "700", fontSize: 16 },
  camera: { flex: 1 },
  centered: { flex: 1, alignItems: "center", justifyContent: "center", padding: 20 },
  scanResultArea: { padding: 16, gap: 8, backgroundColor: "#0f172a" },
  scanAgainButton: { alignSelf: "flex-start" },
  scanAgainButtonText: { color: theme.accentLight, fontWeight: "600" },
});

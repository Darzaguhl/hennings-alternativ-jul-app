import { useCallback, useEffect, useState } from "react";
import { CameraType, CameraView, useCameraPermissions } from "expo-camera";
import {
  ActivityIndicator,
  Alert,
  Modal,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { theme } from "../constants/theme";
import { useAuth } from "../utils/AuthContext";
import { clock, errorMessage } from "../utils/format";
import type { Shift } from "../utils/types";
import { Badge, Button, Card, text } from "./ui/kit";
import DoorCodeScreen from "./DoorCodeScreen";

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

// The code on the screen at the door changes every half minute and the server checks it, so a
// volunteer must scan the live one. It always starts with this, which lets us say "that's not it"
// before asking the server.
const CODE_PREFIX = "haj:";

// "self": a volunteer checking themselves in (the I dag screen).
// "staff": showing the code at the door (the Drift screen).
export default function CheckinSection({
  mode,
  eventId,
  checkedInAt,
  vakt,
  onResolved,
}: {
  mode: "self" | "staff";
  eventId: number;
  checkedInAt?: string | null;
  /** The vakt the check-in is for, when the viewer has one now. */
  vakt?: string;
  onResolved?: () => void;
}) {
  const { apiFetch } = useAuth();

  const [displayModalVisible, setDisplayModalVisible] = useState(false);
  const [scanModalVisible, setScanModalVisible] = useState(false);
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
    () => {
      resetScanState();
      setScanModalVisible(true);
    },
    [resetScanState]
  );

  const closeScanModal = useCallback(() => {
    setScanModalVisible(false);
    resetScanState();
  }, [resetScanState]);

  const performSelfCheckin = useCallback(async (code: string) => {
    const response = await apiFetch(`/api/events/${eventId}/self-checkin/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok && response.status !== 202) {
      throw new Error(errorMessage(body, "Kunne ikke sjekke inn."));
    }
    return body as CheckinResult;
  }, [apiFetch, eventId]);

  const handleBarCodeScanned = useCallback(
    async ({ data }: { data: string }) => {
      if (!scanModalVisible || scanLoading) return;
      const trimmed = data?.trim();
      if (!trimmed || trimmed === lastScannedCode) return;

      if (!trimmed.startsWith(CODE_PREFIX)) {
        setLastScannedCode(trimmed);
        Alert.alert("Feil kode", "Dette er ikke innsjekkingskoden. Skann koden på skjermen ved inngangen.");
        return;
      }

      setScanLoading(true);
      setLastScannedCode(trimmed);
      try {
        const result = await performSelfCheckin(trimmed);
        setScanResult(result);
        onResolved?.();
      } catch (err: any) {
        console.error("Error processing check-in scan", err);
        Alert.alert("Feil", err?.message ?? "Kunne ikke behandle QR-koden.");
      } finally {
        setScanLoading(false);
      }
    },
    [lastScannedCode, onResolved, performSelfCheckin, scanLoading, scanModalVisible]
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

  if (mode === "staff") {
    return (
      <Card>
        <Text style={text.label}>INNSJEKK</Text>
        <Text style={text.muted}>De frivillige skanner koden selv.</Text>
        <Button label="Vis innsjekkingskoden" onPress={() => setDisplayModalVisible(true)} />
        <DoorCodeScreen eventId={eventId} visible={displayModalVisible} onClose={() => setDisplayModalVisible(false)} />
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
          <Text style={text.muted}>Skann koden på skjermen ved inngangen når du kommer.</Text>
          <Button label="Skann for å sjekke inn" onPress={() => openScanModal()} />
          {scanModal}
        </>
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  helperText: { fontSize: 13, color: "#64748b" },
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

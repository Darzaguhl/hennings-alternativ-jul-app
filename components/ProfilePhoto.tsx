import * as ImagePicker from "expo-image-picker";
import { useState } from "react";
import { Platform, StyleSheet, Text, View } from "react-native";
import { appendPhoto } from "../utils/appendPhoto";
import { useAuth } from "../utils/AuthContext";
import { errorMessage } from "../utils/format";
import Avatar from "./Avatar";
import { Button, Card, text } from "./ui/kit";

// Square, and saved as a JPEG so the phone's own formats work too.
const PICK: ImagePicker.ImagePickerOptions = { mediaTypes: ["images"], allowsEditing: true, aspect: [1, 1], quality: 0.7 };

/** «Profilbildet ditt»: choose or take one, or remove it. */
export default function ProfilePhoto() {
  const { currentUser, apiFetch, refreshCurrentUser } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (!currentUser) return null;
  const path = `/api/users/${currentUser.id}/photo/`;

  const send = async (init: RequestInit) => {
    const response = await apiFetch(path, init);
    if (!response.ok) {
      setError(errorMessage(await response.json().catch(() => null), "Kunne ikke lagre bildet."));
      return;
    }
    await refreshCurrentUser();
  };

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (err) {
      console.error("Error changing the profile picture", err);
      setError("Kunne ikke lagre bildet. Sjekk nettforbindelsen og prøv igjen.");
    } finally {
      setBusy(false);
    }
  };

  const upload = async (result: ImagePicker.ImagePickerResult) => {
    if (result.canceled) return;
    const formData = new FormData();
    await appendPhoto(formData, result.assets[0].uri, "meg.jpg");
    await send({ method: "POST", body: formData });
  };

  const choose = () => run(async () => upload(await ImagePicker.launchImageLibraryAsync(PICK)));

  const take = () =>
    run(async () => {
      const permission = await ImagePicker.requestCameraPermissionsAsync();
      if (!permission.granted) {
        setError("Appen har ikke tilgang til kameraet. Du kan slå det på i innstillingene på telefonen.");
        return;
      }
      await upload(await ImagePicker.launchCameraAsync({ ...PICK, cameraType: ImagePicker.CameraType.front }));
    });

  return (
    <Card>
      <Text style={text.label}>PROFILBILDET DITT</Text>
      <View style={styles.row}>
        <Avatar person={currentUser} size={88} />
        <Text style={[text.muted, styles.hint]}>
          Bildet ser koordinatorer, admin og eiere, og de som leder oppgaven din. Er du oppgaveleder, ser også de på
          oppgaven din det.
        </Text>
      </View>
      {error ? <Text style={text.error}>{error}</Text> : null}
      <Button label={currentUser.photo ? "Velg et annet bilde" : "Velg bilde"} busy={busy} onPress={choose} />
      {Platform.OS !== "web" ? <Button label="Ta bilde" variant="secondary" disabled={busy} onPress={take} /> : null}
      {currentUser.photo ? (
        <Button label="Fjern bildet" variant="secondary" disabled={busy} onPress={() => run(() => send({ method: "DELETE" }))} />
      ) : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: "row", alignItems: "center", gap: 12 },
  hint: { flex: 1 },
});

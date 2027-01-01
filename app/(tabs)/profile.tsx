import { useRouter } from "expo-router";
import React, { useEffect, useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";
import { HotelCard } from "../../components/HotelCard";
import ProfileCards from "../../components/ProfileCards";
import ProfilePhoto from "../../components/ProfilePhoto";
import { Button, Card, Screen, text } from "../../components/ui/kit";
import { colors, theme } from "../../constants/theme";
import { useAuth } from "../../utils/AuthContext";

export default function ProfileScreen() {
  const { logout, currentUser, apiFetch, refreshCurrentUser } = useAuth();
  const router = useRouter();

  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    setFirstName(currentUser?.first_name ?? "");
    setLastName(currentUser?.last_name ?? "");
  }, [currentUser]);

  const handleLogout = async () => {
    await logout();
    router.replace("/login");
  };

  // «Slett konto» (an App Store requirement): the details are erased on the server, and
  // what happened -- who turned up, where they were placed -- stays without a name.
  const [deleting, setDeleting] = useState(false);
  const [confirmWord, setConfirmWord] = useState("");
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  const deleteAccount = async () => {
    setDeleteBusy(true);
    setDeleteError("");
    try {
      const response = await apiFetch("/api/users/me/delete/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: confirmWord.trim() }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        setDeleteError(body?.detail || "Kunne ikke slette kontoen. Prøv igjen.");
        return;
      }
      await logout();
      router.replace("/login");
    } catch {
      setDeleteError("Kunne ikke slette kontoen. Sjekk nettforbindelsen og prøv igjen.");
    } finally {
      setDeleteBusy(false);
    }
  };

  const saveName = async () => {
    if (!currentUser) return;
    setSaving(true);
    setError("");
    setSaved(false);
    try {
      const response = await apiFetch(`/api/users/${currentUser.id}/`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ first_name: firstName.trim(), last_name: lastName.trim() }),
      });
      if (!response.ok) throw new Error("save failed");
      await refreshCurrentUser();
      setSaved(true);
    } catch {
      setError("Kunne ikke lagre navnet. Prøv igjen.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Screen back title="Profil" subtitle={currentUser?.email}>
      <ProfilePhoto />
      <ProfileCards />
      <Card>
        <Text style={text.label}>NAVN</Text>
        <Text style={text.muted}>Slik kjenner de andre deg igjen på listene.</Text>
        <View style={styles.row}>
          <TextInput
            style={styles.input}
            value={firstName}
            onChangeText={(value) => {
              setFirstName(value);
              setSaved(false);
            }}
            placeholder="Fornavn"
            placeholderTextColor={colors.ink400}
            autoCapitalize="words"
          />
          <TextInput
            style={styles.input}
            value={lastName}
            onChangeText={(value) => {
              setLastName(value);
              setSaved(false);
            }}
            placeholder="Etternavn"
            placeholderTextColor={colors.ink400}
            autoCapitalize="words"
          />
        </View>
        {error ? <Text style={text.error}>{error}</Text> : null}
        {saved ? <Text style={text.muted}>Lagret.</Text> : null}
        <Button label="Lagre navn" busy={saving} onPress={saveName} />
      </Card>
      <HotelCard />
      <Button label="Logg ut" variant="danger" onPress={handleLogout} />
      <Card>
        <Text style={text.heading}>Slett konto</Text>
        <Text style={text.muted}>
          Navn, kontaktopplysninger, notater og innlogginger slettes for godt. Hvem som møtte og hvor de var, blir stående
          uten navn, så arrangørene beholder tallene sine. Du kan melde deg på igjen senere som ny frivillig.
        </Text>
        {deleting ? (
          <>
            <TextInput
              style={styles.input}
              value={confirmWord}
              onChangeText={setConfirmWord}
              placeholder="Skriv SLETT for å bekrefte"
              placeholderTextColor={colors.ink400}
              autoCapitalize="characters"
              autoCorrect={false}
            />
            {deleteError ? <Text style={text.error}>{deleteError}</Text> : null}
            <Button
              label="Slett kontoen min for alltid"
              variant="danger"
              busy={deleteBusy}
              disabled={confirmWord.trim() !== "SLETT"}
              onPress={deleteAccount}
            />
            <Button label="Avbryt" variant="secondary" onPress={() => { setDeleting(false); setConfirmWord(""); setDeleteError(""); }} />
          </>
        ) : (
          <Button label="Slett kontoen min" variant="danger" onPress={() => setDeleting(true)} />
        )}
      </Card>
    </Screen>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: "row", gap: 10 },
  input: {
    flex: 1,
    minWidth: 0,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: 12,
    padding: 12,
    fontSize: 15,
    color: theme.text,
    backgroundColor: theme.background,
  },
});

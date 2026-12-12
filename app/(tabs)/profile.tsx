import { useRouter } from "expo-router";
import React, { useEffect, useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";
import { Button, Card, Screen, text } from "../../components/ui/kit";
import { colors, theme } from "../../constants/theme";
import { useAuth } from "../AuthContext";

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
      <Button label="Logg ut" variant="danger" onPress={handleLogout} />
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

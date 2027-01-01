import { Ionicons } from "@expo/vector-icons";
import { useFocusEffect, useRouter } from "expo-router";
import React, { useCallback, useState } from "react";
import { ActivityIndicator, Platform, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { WebView } from "react-native-webview";
import { TAB_BAR_SPACE, text } from "../../components/ui/kit";
import { fonts, theme } from "../../constants/theme";
import { useEvent } from "../../utils/EventContext";
import { errorMessage } from "../../utils/format";
import { useAuth } from "../../utils/AuthContext";

// The 3D map of the house, opening on one's own oppgave once it is published. The page comes from the server and is only looked at here;
// it is planned on the dashboard. It gets no login: what it needs is already in it.
export default function MapScreen() {
  const { apiFetch } = useAuth();
  const { event } = useEvent();
  const router = useRouter();
  const [html, setHtml] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!event) return;
    try {
      const response = await apiFetch(`/api/events/${event.id}/map/?les=1`);
      const body = await response.json().catch(() => null);
      if (!response.ok) return setError(errorMessage(body, "Kunne ikke hente kartet."));
      setHtml(body.html);
      setError(null);
    } catch (err) {
      console.error("Error loading the map", err);
      setError("Fikk ikke kontakt. Prøv igjen.");
    }
  }, [apiFetch, event]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  return (
    <SafeAreaView style={styles.safe} edges={["top", "left", "right"]}>
      <TouchableOpacity
        accessibilityRole="button"
        onPress={() => (router.canGoBack() ? router.back() : router.replace("/events"))}
        style={styles.back}
      >
        <Ionicons name="chevron-back" size={18} color={theme.primary} />
        <Text style={styles.backText}>Tilbake</Text>
      </TouchableOpacity>
      <View style={styles.map}>
        {error ? <Text style={[text.error, styles.message]}>{error}</Text> : null}
        {!html && !error ? <ActivityIndicator color={theme.primary} style={styles.message} /> : null}
        {html ? (
          Platform.OS === "web" ? (
            // No web view in a browser: the same page in a sandboxed frame.
            <iframe title="Kart over huset" srcDoc={html} sandbox="allow-scripts" style={{ flex: 1, border: 0 }} />
          ) : (
            <WebView originWhitelist={["*"]} source={{ html }} style={styles.view} />
          )
        ) : null}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: theme.background, paddingBottom: TAB_BAR_SPACE - 30 },
  back: { flexDirection: "row", alignItems: "center", gap: 2, paddingHorizontal: 20, paddingVertical: 8 },
  backText: { fontSize: 15, fontFamily: fonts.bodyMedium, color: theme.primary },
  map: { flex: 1 },
  view: { flex: 1, backgroundColor: theme.background },
  message: { padding: 20 },
});

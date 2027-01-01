import React, { useEffect } from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import { Badge, Card, EmptyState, Screen, text } from "../../components/ui/kit";
import { theme } from "../../constants/theme";
import { useAuth } from "../../utils/AuthContext";
import { sentLabel } from "../../utils/format";
import { useMessages } from "../../utils/useMessages";

// «Beskjeder»: everything sent to the volunteer, by e-mail or as an alert, newest first. Only one's own.
export default function MessagesScreen() {
  const { apiFetch } = useAuth();
  const { data, failed, reload } = useMessages();
  const newest = data?.messages[0]?.id;
  const unread = data?.unread ?? 0;

  // Opening the list is reading it. What arrives meanwhile stays new.
  useEffect(() => {
    if (!newest || !unread) return;
    apiFetch("/api/users/me/messages/read/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ up_to: newest }),
    }).catch((err) => console.error("Error marking the messages read", err));
  }, [apiFetch, newest, unread]);

  return (
    <Screen back title="Beskjeder" onRefresh={reload}>
      {failed ? <Text style={text.error}>Kunne ikke laste beskjedene. Dra ned for å prøve igjen.</Text> : null}
      {!data && !failed ? <ActivityIndicator color={theme.primary} /> : null}
      {data && !data.messages.length ? (
        <EmptyState
          icon="mail-outline"
          title="Ingen beskjeder ennå"
          text="Her kommer det du får beskjed om, som plassering og endringer i vaktene dine."
        />
      ) : null}
      {data?.messages.map((m) => (
        <Card key={m.id} style={m.unread ? styles.unread : undefined}>
          <View style={styles.line}>
            <Text style={[text.heading, styles.title]}>{m.title}</Text>
            {m.unread ? <Badge tone="warning" label="Ny" /> : null}
          </View>
          <Text style={text.muted}>{sentLabel(m.created_at)}</Text>
          <Text style={text.body}>{m.body}</Text>
        </Card>
      ))}
    </Screen>
  );
}

const styles = StyleSheet.create({
  unread: { borderColor: theme.accent, borderWidth: 2 },
  line: { flexDirection: "row", alignItems: "center", gap: 8 },
  title: { flex: 1 },
});

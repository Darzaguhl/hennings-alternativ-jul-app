import { Ionicons } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import React, { useCallback, useState } from "react";
import {
  ActivityIndicator,
  RefreshControl,
  ScrollView,
  StyleProp,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
  ViewStyle,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { useAuth } from "../../utils/AuthContext";
import { colors, fonts, theme } from "../../constants/theme";
import { useEvent } from "../../utils/EventContext";
import { clock, initials } from "../../utils/format";

type IconName = React.ComponentProps<typeof Ionicons>["name"];

/** Room for the floating tab bar under the last card. */
export const TAB_BAR_SPACE = 120;

/**
 * The frame every screen shares: event name, big title, a short subtitle, the
 * viewer's initials (opens the profile), pull to refresh and "updated at".
 */
export function Screen({
  title,
  subtitle,
  back,
  onRefresh,
  updatedAt,
  children,
}: {
  title: string;
  subtitle?: string;
  back?: boolean;
  onRefresh?: () => Promise<unknown>;
  updatedAt?: Date | null;
  children: React.ReactNode;
}) {
  const router = useRouter();
  const { currentUser } = useAuth();
  const { event } = useEvent();
  const [refreshing, setRefreshing] = useState(false);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    await onRefresh?.();
    setRefreshing(false);
  }, [onRefresh]);

  return (
    <SafeAreaView style={styles.safe} edges={["top", "left", "right"]}>
      <ScrollView
        contentContainerStyle={styles.content}
        keyboardShouldPersistTaps="handled"
        refreshControl={onRefresh ? <RefreshControl refreshing={refreshing} onRefresh={refresh} /> : undefined}
      >
        <View style={styles.header}>
          <View style={styles.headerText}>
            {back ? (
              <TouchableOpacity
                accessibilityRole="button"
                onPress={() => (router.canGoBack() ? router.back() : router.replace("/events"))}
                style={styles.back}
              >
                <Ionicons name="chevron-back" size={18} color={theme.primary} />
                <Text style={styles.backText}>Tilbake</Text>
              </TouchableOpacity>
            ) : (
              <Text style={styles.org} numberOfLines={1}>
                {(event?.title ?? "Hennings Alternativ Jul").toUpperCase()}
              </Text>
            )}
            <Text style={styles.title}>{title}</Text>
            {subtitle ? <Text style={styles.subtitle}>{subtitle}</Text> : null}
          </View>
          {!back && (
            <TouchableOpacity
              accessibilityRole="button"
              accessibilityLabel="Profil"
              onPress={() => router.push("/profile")}
              style={styles.avatar}
            >
              <Text style={styles.avatarText}>{initials(currentUser)}</Text>
            </TouchableOpacity>
          )}
        </View>
        {children}
        {updatedAt ? <Text style={styles.updated}>Oppdatert kl. {clock(updatedAt)}</Text> : null}
      </ScrollView>
    </SafeAreaView>
  );
}

export function Card({ children, style }: { children: React.ReactNode; style?: StyleProp<ViewStyle> }) {
  return <View style={[styles.card, style]}>{children}</View>;
}

export function Button({
  label,
  onPress,
  variant = "primary",
  disabled,
  busy,
}: {
  label: string;
  onPress: () => void;
  variant?: "primary" | "secondary" | "danger";
  disabled?: boolean;
  busy?: boolean;
}) {
  return (
    <TouchableOpacity
      accessibilityRole="button"
      style={[styles.button, styles[variant], (disabled || busy) && styles.disabled]}
      onPress={onPress}
      disabled={disabled || busy}
    >
      {busy ? (
        <ActivityIndicator color={theme.primaryDark} />
      ) : (
        <Text style={[styles.buttonText, variant === "danger" && { color: theme.danger }]}>{label}</Text>
      )}
    </TouchableOpacity>
  );
}

const BADGE_TONES = {
  neutral: { backgroundColor: colors.cream100, color: colors.ink700 },
  success: { backgroundColor: "#e3efe5", color: colors.green700 },
  warning: { backgroundColor: "#f6ecd5", color: "#7a5a17" },
  critical: { backgroundColor: "#f6e2dd", color: colors.red600 },
} as const;

export function Badge({ label, tone = "neutral" }: { label: string; tone?: keyof typeof BADGE_TONES }) {
  const { backgroundColor, color } = BADGE_TONES[tone];
  return (
    <View style={[styles.badge, { backgroundColor }]}>
      <Text style={[styles.badgeText, { color }]}>{label}</Text>
    </View>
  );
}

export function EmptyState({
  icon,
  title,
  text,
  children,
}: {
  icon: IconName;
  title: string;
  text: string;
  children?: React.ReactNode;
}) {
  return (
    <Card style={styles.empty}>
      <Ionicons name={icon} size={40} color={colors.ink400} />
      <Text style={styles.emptyTitle}>{title}</Text>
      <Text style={styles.emptyText}>{text}</Text>
      {children}
    </Card>
  );
}

export const text = StyleSheet.create({
  heading: { fontSize: 18, fontFamily: fonts.display, color: theme.primaryDark },
  body: { fontSize: 15, fontFamily: fonts.body, color: theme.text },
  strong: { fontSize: 16, fontFamily: fonts.bodySemiBold, color: theme.text },
  muted: { fontSize: 13, fontFamily: fonts.body, color: theme.textMuted },
  label: { fontSize: 12, fontFamily: fonts.bodySemiBold, color: colors.ink400, letterSpacing: 0.8 },
  error: { fontSize: 13, fontFamily: fonts.bodyMedium, color: theme.danger },
});

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: theme.background },
  content: { padding: 20, gap: 14, paddingBottom: TAB_BAR_SPACE },
  header: { flexDirection: "row", alignItems: "flex-end", gap: 12, marginBottom: 6 },
  headerText: { flex: 1, gap: 2 },
  org: { fontSize: 12, fontFamily: fonts.bodySemiBold, color: theme.textMuted, letterSpacing: 0.8 },
  title: { fontSize: 34, fontFamily: fonts.displayBold, color: theme.primaryDark },
  subtitle: { fontSize: 15, fontFamily: fonts.body, color: theme.textMuted },
  back: { flexDirection: "row", alignItems: "center", gap: 2, paddingVertical: 4 },
  backText: { fontSize: 15, fontFamily: fonts.bodyMedium, color: theme.primary },
  avatar: {
    width: 46,
    height: 46,
    borderRadius: 23,
    backgroundColor: theme.primary,
    alignItems: "center",
    justifyContent: "center",
  },
  avatarText: { fontFamily: fonts.bodySemiBold, fontSize: 16, color: colors.cream50 },
  updated: { textAlign: "center", fontSize: 12, fontFamily: fonts.body, color: colors.ink400, marginTop: 6 },
  card: {
    backgroundColor: theme.surface,
    borderRadius: 20,
    borderWidth: 1,
    borderColor: theme.border,
    padding: 16,
    gap: 10,
  },
  button: { minHeight: 46, borderRadius: 12, paddingHorizontal: 16, alignItems: "center", justifyContent: "center" },
  primary: { backgroundColor: theme.accent },
  secondary: { backgroundColor: colors.cream100, borderWidth: 1, borderColor: theme.border },
  danger: { backgroundColor: "#f6e2dd" },
  disabled: { opacity: 0.5 },
  buttonText: { fontFamily: fonts.bodySemiBold, fontSize: 15, color: theme.primaryDark },
  badge: { alignSelf: "flex-start", borderRadius: 999, paddingHorizontal: 10, paddingVertical: 4 },
  badgeText: { fontSize: 12, fontFamily: fonts.bodySemiBold },
  empty: { alignItems: "center", paddingVertical: 32 },
  emptyTitle: { fontSize: 18, fontFamily: fonts.bodySemiBold, color: theme.text, textAlign: "center" },
  emptyText: { fontSize: 14, fontFamily: fonts.body, color: theme.textMuted, textAlign: "center" },
});

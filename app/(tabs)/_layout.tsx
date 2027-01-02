import { Ionicons } from "@expo/vector-icons";
import { Tabs, useRouter } from "expo-router";
import React, { useEffect } from "react";
import { ActivityIndicator, ColorValue, StyleSheet, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { colors, fonts, theme } from "../../constants/theme";
import { EventProvider, useEvent } from "../../utils/EventContext";
import { useAlertTap } from "../../utils/useAlertTap";
import { useAuth } from "../../utils/AuthContext";

type IconName = React.ComponentProps<typeof Ionicons>["name"];

const icon = (name: IconName, focusedName: IconName) =>
  function TabIcon({ color, focused }: { color: ColorValue; focused: boolean }) {
    // The tints below are plain hex strings.
    return <Ionicons name={focused ? focusedName : name} size={24} color={color as string} />;
  };

function TabBar() {
  const insets = useSafeAreaInsets();
  const { isLeader, isStaff, seesHendelser } = useEvent();
  useAlertTap();

  return (
    <Tabs
      // «Tilbake» goes to the screen one came from, not always to «I dag».
      backBehavior="history"
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: theme.primary,
        tabBarInactiveTintColor: colors.ink400,
        tabBarActiveBackgroundColor: colors.cream100,
        tabBarLabelStyle: styles.label,
        tabBarItemStyle: styles.item,
        tabBarStyle: [styles.bar, { bottom: Math.max(insets.bottom, 12) }],
      }}
    >
      <Tabs.Screen name="events/index" options={{ title: "I dag", tabBarIcon: icon("today-outline", "today") }} />
      <Tabs.Screen name="vakter" options={{ title: "Vakter", tabBarIcon: icon("calendar-outline", "calendar") }} />
      {/* Only those who need them get the last two. */}
      <Tabs.Screen
        name="team"
        options={{ title: "Team", tabBarIcon: icon("people-outline", "people"), href: isStaff || isLeader ? undefined : null }}
      />
      <Tabs.Screen
        name="drift"
        options={{
          title: "Drift",
          tabBarIcon: icon("construct-outline", "construct"),
          href: seesHendelser ? undefined : null,
        }}
      />
      {/* Reached from the initials and from links, not from the bar. */}
      <Tabs.Screen name="profile" options={{ href: null }} />
      <Tabs.Screen name="historie" options={{ href: null }} />
      <Tabs.Screen name="beskjeder" options={{ href: null }} />
      <Tabs.Screen name="kart" options={{ href: null }} />
      <Tabs.Screen name="lager" options={{ href: null }} />
    </Tabs>
  );
}

export default function TabsLayout() {
  const { token, loading } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !token) router.replace("/login");
  }, [loading, token, router]);

  if (loading || !token) {
    return (
      <View style={styles.loading}>
        <ActivityIndicator size="large" color={theme.primary} />
      </View>
    );
  }

  return (
    <EventProvider>
      <TabBar />
    </EventProvider>
  );
}

const styles = StyleSheet.create({
  loading: { flex: 1, justifyContent: "center", alignItems: "center", backgroundColor: theme.background },
  bar: {
    position: "absolute",
    left: 14,
    right: 14,
    height: 66,
    paddingTop: 6,
    paddingBottom: 6,
    paddingHorizontal: 6,
    borderRadius: 33,
    borderTopWidth: 1,
    borderWidth: 1,
    borderColor: theme.border,
    borderTopColor: theme.border,
    backgroundColor: theme.surface,
    elevation: 8,
    shadowColor: colors.ink900,
    shadowOpacity: 0.12,
    shadowRadius: 14,
    shadowOffset: { width: 0, height: 4 },
  },
  item: { borderRadius: 27, overflow: "hidden" },
  label: { fontSize: 11, fontFamily: fonts.bodySemiBold },
});

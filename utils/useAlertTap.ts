import * as Notifications from "expo-notifications";
import { useRouter } from "expo-router";
import { useEffect } from "react";
import { Platform } from "react-native";

/** A tap on an urgent-hendelse alert opens Drift, where the text is. */
export function useAlertTap() {
  const router = useRouter();

  useEffect(() => {
    if (Platform.OS === "web") return;
    const open = (response: Notifications.NotificationResponse | null) => {
      if (response?.notification.request.content.data?.type !== "incident") return;
      router.push("/drift");
      // Handled: without this the next start of the app would go there again.
      Notifications.clearLastNotificationResponseAsync().catch(() => {});
    };
    // The tap that started the app, then the ones while it is running.
    Notifications.getLastNotificationResponseAsync().then(open).catch(() => {});
    const subscription = Notifications.addNotificationResponseReceivedListener(open);
    return () => subscription.remove();
  }, [router]);
}

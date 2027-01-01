import * as Notifications from "expo-notifications";
import { useRouter } from "expo-router";
import { useEffect } from "react";
import { Platform } from "react-native";

// Where a tap on each kind of alert goes: Drift for what a leader answers, «I dag» for one's own answer and
// new oppgave, and «Beskjeder» where the alert is only the start of the message.
const TARGETS: Record<string, "/drift" | "/events" | "/beskjeder"> = {
  incident: "/drift",
  floor_request: "/drift",
  floor_answer: "/events",
  help_move: "/events",
  placement: "/beskjeder",
  drive: "/beskjeder",
};

/** A tap on an alert opens the screen it is about. */
export function useAlertTap() {
  const router = useRouter();

  useEffect(() => {
    if (Platform.OS === "web") return;
    const open = (response: Notifications.NotificationResponse | null) => {
      const target = TARGETS[String(response?.notification.request.content.data?.type)];
      if (!target) return;
      router.push(target);
      // Handled: without this the next start of the app would go there again.
      Notifications.clearLastNotificationResponseAsync().catch(() => {});
    };
    // The tap that started the app, then the ones while it is running.
    Notifications.getLastNotificationResponseAsync().then(open).catch(() => {});
    const subscription = Notifications.addNotificationResponseReceivedListener(open);
    return () => subscription.remove();
  }, [router]);
}

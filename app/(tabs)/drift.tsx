import React from "react";
import ArrangementSection from "../../components/ArrangementSection";
import CheckinSection from "../../components/CheckinSection";
import NyVakt from "../../components/NyVakt";
import PoolSection from "../../components/PoolSection";
import { Screen } from "../../components/ui/kit";
import { useEvent } from "../../utils/EventContext";

export default function DriftScreen() {
  const { event, isStaff, isAdmin, isLeader, reload } = useEvent();

  return (
    <Screen title="Drift" subtitle="Innsjekk og fordeling" onRefresh={reload}>
      {event && isStaff && (
        <CheckinSection
          mode="staff"
          eventId={event.id}
          eventCode={event.code}
          checkinMode={event.checkin_mode ?? "event_qr"}
        />
      )}
      {event && (isStaff || isLeader) && <PoolSection eventId={event.id} leaderOnly={!isStaff} />}
      {event && isAdmin && <NyVakt eventId={event.id} onCreated={reload} />}
      {isAdmin && <ArrangementSection />}
    </Screen>
  );
}

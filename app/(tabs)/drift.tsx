import React from "react";
import CheckinSection from "../../components/CheckinSection";
import HendelserSection from "../../components/HendelserSection";
import PoolSection from "../../components/PoolSection";
import { Screen } from "../../components/ui/kit";
import { useEvent } from "../../utils/EventContext";

// For what happens on the night. Setting up arrangement, vakter and oppgaver is done in the admin dashboard.
export default function DriftScreen() {
  const { event, isStaff, isLeader, seesHendelser, reload } = useEvent();

  return (
    <Screen title="Drift" subtitle="Hendelser, innsjekk og fordeling" onRefresh={reload}>
      {event && seesHendelser && <HendelserSection eventId={event.id} />}
      {event && isStaff && (
        <CheckinSection
          mode="staff"
          eventId={event.id}
        />
      )}
      {event && (isStaff || isLeader) && <PoolSection eventId={event.id} leaderOnly={!isStaff} />}
    </Screen>
  );
}

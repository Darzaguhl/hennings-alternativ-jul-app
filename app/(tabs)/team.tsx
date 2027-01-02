import React from "react";
import TeamSection from "../../components/TeamSection";
import { EmptyState, Screen } from "../../components/ui/kit";
import { useEvent } from "../../utils/EventContext";

export default function TeamScreen() {
  const { event, isLeader, isStaff, reload } = useEvent();

  return (
    <Screen title="Team" subtitle={isStaff ? "Alle på vaktene" : "De du leder"} onRefresh={reload}>
      {event && (isStaff || isLeader) ? (
        <TeamSection eventId={event.id} all={isStaff} />
      ) : (
        <EmptyState icon="people-outline" title="Ingen team" text="Du leder ingen oppgaver i år." />
      )}
    </Screen>
  );
}

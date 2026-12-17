import React from "react";
import TeamSection from "../../components/TeamSection";
import { EmptyState, Screen } from "../../components/ui/kit";
import { useEvent } from "../../utils/EventContext";

export default function TeamScreen() {
  const { event, isLeader, reload } = useEvent();

  return (
    <Screen title="Team" subtitle="De du leder" onRefresh={reload}>
      {event && isLeader ? (
        <TeamSection eventId={event.id} />
      ) : (
        <EmptyState icon="people-outline" title="Ingen team" text="Du leder ingen oppgaver i år." />
      )}
    </Screen>
  );
}

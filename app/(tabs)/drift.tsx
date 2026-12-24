import React from "react";
import ArrangementSection from "../../components/ArrangementSection";
import CheckinSection from "../../components/CheckinSection";
import HendelserSection from "../../components/HendelserSection";
import NyVakt from "../../components/NyVakt";
import PoolSection from "../../components/PoolSection";
import { Screen } from "../../components/ui/kit";
import { useEvent } from "../../utils/EventContext";

export default function DriftScreen() {
  const { event, isStaff, isAdmin, isLeader, seesHendelser, reload } = useEvent();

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
      {event && isAdmin && <NyVakt eventId={event.id} onCreated={reload} />}
      {isAdmin && <ArrangementSection />}
    </Screen>
  );
}

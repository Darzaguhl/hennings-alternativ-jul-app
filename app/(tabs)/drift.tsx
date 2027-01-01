import React, { useState } from "react";
import { Text } from "react-native";
import BemanningSection from "../../components/BemanningSection";
import CheckinSection from "../../components/CheckinSection";
import HendelserSection from "../../components/HendelserSection";
import PoolSection from "../../components/PoolSection";
import { Screen, text } from "../../components/ui/kit";
import { useEvent } from "../../utils/EventContext";
import { useLive } from "../../utils/useLive";

// For what happens on the night. Setting up arrangement, vakter and oppgaver is done in the admin dashboard.
export default function DriftScreen() {
  const { event, isStaff, runsOppgaver, isLeader, seesHendelser, reload } = useEvent();
  const live = useLive(seesHendelser ? event?.id : undefined);
  // Someone sent to another oppgave is no longer waiting, so the pool is read again.
  const [moves, setMoves] = useState(0);

  const refresh = async () => {
    await Promise.all([reload(), live.reload()]);
    setMoves((n) => n + 1);
  };

  return (
    <Screen title="Drift" subtitle="Bemanning, hendelser og innsjekk" onRefresh={refresh}>
      {live.stale && <Text style={text.error}>Kunne ikke oppdatere. Sjekk nettet.</Text>}
      {event && seesHendelser && live.data && (
        <BemanningSection
          eventId={event.id}
          vakter={live.data.running ?? []}
          reload={live.reload}
          onMoved={() => setMoves((n) => n + 1)}
        />
      )}
      {event && seesHendelser && <HendelserSection eventId={event.id} data={live.data} reload={live.reload} />}
      {event && isStaff && <CheckinSection mode="staff" eventId={event.id} />}
      {event && (isStaff || isLeader) && <PoolSection key={moves} eventId={event.id} leaderOnly={!runsOppgaver} />}
    </Screen>
  );
}

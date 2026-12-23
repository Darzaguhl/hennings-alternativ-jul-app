import { useFocusEffect } from "expo-router";
import React, { useCallback, useState } from "react";
import { Text } from "react-native";
import { useAuth } from "../app/AuthContext";
import { dayLabel } from "../utils/format";
import { Card, text } from "./ui/kit";

type Room = { id: number; hotel: string; check_in: string; check_out: string; rooms: number; confirmed: boolean };

// Your own hotel rooms, if the organisers have booked any. Nothing is shown when there is none.
export function HotelCard() {
  const { apiFetch } = useAuth();
  const [rooms, setRooms] = useState<Room[]>([]);

  useFocusEffect(
    useCallback(() => {
      let gone = false;
      apiFetch("/api/my-hotel/")
        .then((response) => (response.ok ? response.json() : []))
        .then((rows) => {
          if (!gone) setRooms(rows);
        })
        .catch(() => {}); // no connection: keep what is already shown
      return () => {
        gone = true;
      };
    }, [apiFetch]),
  );

  if (!rooms.length) return null;
  return (
    <Card>
      <Text style={text.label}>HOTELL</Text>
      {rooms.map((room) => (
        <React.Fragment key={room.id}>
          <Text style={text.heading}>{room.hotel || "Hotell kommer"}</Text>
          <Text style={text.muted}>
            {dayLabel(room.check_in)} – {dayLabel(room.check_out)}
            {room.rooms > 1 ? ` · ${room.rooms} rom` : ""}
          </Text>
          <Text style={text.muted}>{room.confirmed ? "Bekreftet" : "Venter på bekreftelse fra hotellet"}</Text>
        </React.Fragment>
      ))}
    </Card>
  );
}

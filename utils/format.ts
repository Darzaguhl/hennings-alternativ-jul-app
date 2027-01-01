// Norwegian dates and times. Written out by hand because the JavaScript
// engine on the phone can't be relied on for the "no-NO" locale.
const WEEKDAYS = ["søndag", "mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag"];
const MONTHS = [
  "januar", "februar", "mars", "april", "mai", "juni",
  "juli", "august", "september", "oktober", "november", "desember",
];

const pad = (value: number) => `${value}`.padStart(2, "0");

export const todayIso = () => {
  const now = new Date();
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
};

/** "2026-12-24" -> "Torsdag 24. desember" */
export const dayLabel = (iso: string) => {
  const date = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(date.getTime())) return iso;
  const weekday = WEEKDAYS[date.getDay()];
  return `${weekday[0].toUpperCase()}${weekday.slice(1)} ${date.getDate()}. ${MONTHS[date.getMonth()]}`;
};

export const timeRange = (start: string, end: string) => `${start.slice(0, 5)}–${end.slice(0, 5)}`;

export const clock = (value: string | Date) => {
  const date = new Date(value);
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
};

export const displayName = (user: { first_name?: string; last_name?: string; email?: string; username?: string }) =>
  `${user.first_name ?? ""} ${user.last_name ?? ""}`.trim() || user.email || user.username || "";

export const initials = (user: { first_name?: string; last_name?: string; email?: string } | null) => {
  if (!user) return "?";
  const letters = `${user.first_name?.[0] ?? ""}${user.last_name?.[0] ?? ""}` || user.email?.[0] || "?";
  return letters.toUpperCase();
};

/** The first readable message in an API error response. */
export const errorMessage = (body: any, fallback: string): string => {
  if (Array.isArray(body)) return body[0] ?? fallback;
  if (body?.detail) return body.detail;
  const first = body && Object.values(body)[0];
  return (Array.isArray(first) ? first[0] : (first as string)) ?? fallback;
};

// When a beskjed came, e.g. «fredag 24. desember kl. 14:05».
export const sentLabel = (iso: string) => {
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${dayLabel(`${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`)} kl. ${clock(d)}`;
};

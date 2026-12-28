// The colours of the name tags, as on the dashboard. The keys are what the server stores.
export const TAG_COLOURS: Record<string, string> = {
  hvit: "#ffffff",
  gul: "#f2c94c",
  oransje: "#f2994a",
  rød: "#d64545",
  rosa: "#f2a0c0",
  lilla: "#9b6bcc",
  lyseblå: "#a9d8f5",
  blå: "#3b7dd8",
  turkis: "#2bb5b0",
  grønn: "#3fa34d",
  brun: "#8d6e4c",
  grå: "#9a9a9a",
  svart: "#222222",
};

export const colourName = (key: string) => `${key.charAt(0).toUpperCase()}${key.slice(1)} navneskilt`;

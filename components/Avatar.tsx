import { Image, StyleSheet, Text, View } from "react-native";
import { colors, fonts, theme } from "../constants/theme";
import { initials } from "../utils/format";

type Person = { first_name?: string; last_name?: string; email?: string; name?: string; photo?: string | null };

// First and last initial from a whole name, where that is all we have.
const fromName = (name: string) => {
  const parts = name.trim().split(/\s+/);
  return { first_name: parts[0], last_name: parts.length > 1 ? parts[parts.length - 1] : "" };
};

/** A person's picture, or their initials (two characters at most) when there is none. Beside a name, say
 * `onlyPhoto`: without a picture there is then nothing, and no space taken. */
export default function Avatar({ person, size = 40, onlyPhoto = false }: {
  person: Person | null;
  size?: number;
  onlyPhoto?: boolean;
}) {
  const round = { width: size, height: size, borderRadius: size / 2 };
  if (person?.photo) return <Image source={{ uri: person.photo }} style={round} />;
  if (onlyPhoto) return null;
  return (
    <View style={[round, styles.plain]}>
      <Text style={[styles.initials, { fontSize: size * 0.36 }]}>
        {initials(person?.name ? fromName(person.name) : person)}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  plain: { backgroundColor: theme.primary, alignItems: "center", justifyContent: "center" },
  initials: { fontFamily: fonts.bodySemiBold, color: colors.cream50 },
});

import { File } from "expo-file-system";
import { Platform } from "react-native";

// Puts the picture at `uri` in the form as `photo`. React Native's own { uri, name, type } objects don't work
// with this fetch; a browser has no local file to open, so there the picture is read back as a blob.
export async function appendPhoto(formData: FormData, uri: string, name: string) {
  if (Platform.OS === "web") formData.append("photo", await (await fetch(uri)).blob(), name);
  else formData.append("photo", new File(uri) as unknown as Blob);
}

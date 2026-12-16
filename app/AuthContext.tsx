// app/AuthContext.tsx
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import { Platform } from "react-native";
import { registerForPush } from "../utils/push";
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

const ACCESS_TOKEN_KEY = "accessToken";
const REFRESH_TOKEN_KEY = "refreshToken";
// EXPO_PUBLIC_API_BASE_URL points the app at another backend, e.g. a local one.
const API_BASE_URL =
  process.env.EXPO_PUBLIC_API_BASE_URL || "https://hennings-alternativ-jul-api-preprod.onrender.com";

// Session tokens used to sit in plain AsyncStorage -- readable in the clear
// by anyone with file-level access to the device (a lost/unlocked phone, a
// backup, a jailbreak). SecureStore is backed by the iOS Keychain / Android
// Keystore instead. It has no web implementation, though, and this app also
// runs via `expo start --web` for local testing -- so web keeps using
// AsyncStorage (fine there; a browser has no equivalent secure enclave to
// reach for anyway) while real devices get the encrypted store.
const tokenStorage =
  Platform.OS === "web"
    ? {
        getItem: (key: string) => AsyncStorage.getItem(key),
        setItem: (key: string, value: string) => AsyncStorage.setItem(key, value),
        removeItem: (key: string) => AsyncStorage.removeItem(key),
      }
    : {
        getItem: (key: string) => SecureStore.getItemAsync(key),
        setItem: (key: string, value: string) => SecureStore.setItemAsync(key, value),
        removeItem: (key: string) => SecureStore.deleteItemAsync(key),
      };

type FetchArgs = Parameters<typeof fetch>;

interface AuthUser {
  id: number;
  username: string;
  email: string;
  first_name: string;
  last_name: string;
}

// Which "Sign in with Google/Microsoft" options the backend has switched on,
// plus their public client IDs (not secrets). Empty when none are set up.
export interface SocialProviders {
  google?: { client_id: string };
  microsoft?: { client_id: string };
}

export type SocialProvider = "google" | "microsoft";

interface SocialLoginResult {
  created: boolean;
  profileComplete: boolean;
}

// Norwegian text for the backend's error codes (api/social_views.py).
const socialErrorMessage = (code?: string) => {
  switch (code) {
    case "password_account":
      return "Denne e-postadressen har allerede en konto med passord. Logg inn med e-post og passord i stedet.";
    case "email_unverified":
      return "Leverandøren har ikke bekreftet e-postadressen din, så vi kan ikke logge deg inn med den. Prøv en annen konto.";
    case "provider_not_configured":
      return "Denne innloggingsmåten er ikke satt opp ennå.";
    case "inactive":
      return "Kontoen er deaktivert.";
    default:
      return "Kunne ikke logge inn. Prøv igjen.";
  }
};

interface AuthContextType {
  token: string | null;
  refreshToken: string | null;
  currentUser: AuthUser | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  fetchSocialProviders: () => Promise<SocialProviders>;
  socialLogin: (provider: SocialProvider, idToken: string) => Promise<SocialLoginResult>;
  logout: () => Promise<void>;
  apiFetch: (...args: FetchArgs) => ReturnType<typeof fetch>;
  refreshCurrentUser: () => Promise<void>;
}

const noop = async () => {
  throw new Error("Auth context not initialised");
};

const AuthContext = createContext<AuthContextType>({
  token: null,
  refreshToken: null,
  currentUser: null,
  loading: true,
  login: noop,
  fetchSocialProviders: async () => ({}),
  socialLogin: noop,
  logout: noop,
  apiFetch: () => Promise.reject(new Error("Auth context not initialised")),
  refreshCurrentUser: noop,
});

const resolveUrl = (input: FetchArgs[0]) => {
  if (typeof input === "string" && !/^https?:\/\//.test(input)) {
    const prefix = input.startsWith("/") ? "" : "/";
    return `${API_BASE_URL}${prefix}${input}`;
  }
  return input;
};

const buildHeaders = (headers?: HeadersInit) => {
  if (!headers) return new Headers();
  if (headers instanceof Headers) return new Headers(headers);
  return new Headers(headers);
};

export const AuthProvider = ({ children }: { children: React.ReactNode }) => {
  const [token, setToken] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState<string | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);

  // Prime auth state from storage on startup
  useEffect(() => {
    const loadTokens = async () => {
      try {
        const [storedAccess, storedRefresh] = await Promise.all([
          tokenStorage.getItem(ACCESS_TOKEN_KEY),
          tokenStorage.getItem(REFRESH_TOKEN_KEY),
        ]);

        setToken(storedAccess ?? null);
        setRefreshToken(storedRefresh ?? null);
      } catch (err) {
        console.error("Error loading auth tokens", err);
      } finally {
        setLoading(false);
      }
    };

    loadTokens();
  }, []);

  const fetchCurrentUser = useCallback(
    async (access?: string) => {
      const authToken = access ?? token;
      if (!authToken) return;
      try {
        const response = await fetch(`${API_BASE_URL}/api/users/me/`, {
          headers: { Authorization: `Bearer ${authToken}` },
        });
        if (response.ok) {
          const me: AuthUser = await response.json();
          setCurrentUser(me);
        }
      } catch (error) {
        console.error("Failed to load current user", error);
      }
    },
    [token]
  );

  useEffect(() => {
    if (!loading && token && !currentUser) {
      fetchCurrentUser();
    }
  }, [loading, token, currentUser, fetchCurrentUser]);

  const persistTokens = useCallback(async (access: string, refresh: string) => {
    await Promise.all([
      tokenStorage.setItem(ACCESS_TOKEN_KEY, access),
      tokenStorage.setItem(REFRESH_TOKEN_KEY, refresh),
    ]);
    setToken(access);
    setRefreshToken(refresh);
  }, []);

  const clearTokens = useCallback(async () => {
    await Promise.all([
      tokenStorage.removeItem(ACCESS_TOKEN_KEY),
      tokenStorage.removeItem(REFRESH_TOKEN_KEY),
    ]);
    setToken(null);
    setRefreshToken(null);
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/token/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });

      if (!response.ok) {
        const errorBody = await response.json().catch(() => ({}));
        const message = errorBody?.detail ?? errorBody?.email?.[0] ?? "Invalid credentials";
        throw new Error(message);
      }

      const data: { access: string; refresh: string } = await response.json();
      if (!data.access || !data.refresh) {
        throw new Error("Malformed login response");
      }

      await persistTokens(data.access, data.refresh);

      await fetchCurrentUser(data.access);
    } catch (error) {
      console.error("Login failed", error);
      throw error;
    }
  }, [persistTokens, fetchCurrentUser]);

  // Unauthenticated; any failure just means "no social sign-in".
  const fetchSocialProviders = useCallback(async (): Promise<SocialProviders> => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/auth/social/providers/`);
      return response.ok ? await response.json() : {};
    } catch {
      return {};
    }
  }, []);

  // Google/Microsoft ID token -> our own session (the backend verifies the
  // token and creates a volunteer account for a new e-mail). Never grants a
  // role: admin/leader access still comes only from our own memberships.
  const socialLogin = useCallback(
    async (provider: SocialProvider, idToken: string): Promise<SocialLoginResult> => {
      const response = await fetch(`${API_BASE_URL}/api/auth/social/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, id_token: idToken }),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(socialErrorMessage(body?.code));
      if (!body?.access || !body?.refresh) throw new Error("Malformed login response");

      await persistTokens(body.access, body.refresh);
      await fetchCurrentUser(body.access);
      return { created: !!body.created, profileComplete: !!body.profile_complete };
    },
    [persistTokens, fetchCurrentUser]
  );

  // The push token this phone registered for the signed-in person, so it can be taken back on logout.
  const pushToken = useRef<string | null>(null);

  const logout = useCallback(async () => {
    // Best effort: a phone that is logged out shouldn't get this person's notifications.
    if (pushToken.current && token) {
      try {
        await fetch(`${API_BASE_URL}/api/push-token/`, {
          method: "DELETE",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({ token: pushToken.current }),
        });
      } catch {
        // Offline: the backend drops a token the phone stops answering to.
      }
      pushToken.current = null;
    }
    try {
      await clearTokens();
      setCurrentUser(null);
    } catch (error) {
      console.error("Error during logout", error);
      await clearTokens();
      setCurrentUser(null);
    }
  }, [clearTokens, token]);

  const apiFetch = useCallback(
    async (input: FetchArgs[0], init?: FetchArgs[1]) => {
      const url = resolveUrl(input);
      const initialHeaders = buildHeaders(init?.headers);

      if (token) {
        initialHeaders.set("Authorization", `Bearer ${token}`);
      }

      const finalInit: RequestInit = {
        ...init,
        headers: initialHeaders,
      };

      let response = await fetch(url, finalInit);

      if (response.status !== 401 || !refreshToken) {
        return response;
      }

      // Attempt to refresh the access token and retry once
      try {
        const refreshResponse = await fetch(`${API_BASE_URL}/api/token/refresh/`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh: refreshToken }),
        });

        if (!refreshResponse.ok) {
          await logout();
          return response;
        }

        const refreshData: { access?: string; refresh?: string } = await refreshResponse.json();
        if (!refreshData.access) {
          await logout();
          return response;
        }

        // The backend rotates refresh tokens (a fresh one comes back on
        // every /token/refresh/ call, and the one just used gets
        // blacklisted) -- persist it too, or the *next* refresh attempt
        // fails with an already-used token and force-logs the user out.
        if (refreshData.refresh) {
          await tokenStorage.setItem(REFRESH_TOKEN_KEY, refreshData.refresh);
          setRefreshToken(refreshData.refresh);
        }
        await tokenStorage.setItem(ACCESS_TOKEN_KEY, refreshData.access);
        setToken(refreshData.access);

        const retryHeaders = buildHeaders(init?.headers);
        retryHeaders.set("Authorization", `Bearer ${refreshData.access}`);

        response = await fetch(url, {
          ...init,
          headers: retryHeaders,
        });
      } catch (err) {
        console.error("Token refresh failed", err);
        await logout();
      }

      return response;
    },
    [token, refreshToken, logout]
  );

  const refreshCurrentUser = useCallback(() => fetchCurrentUser(), [fetchCurrentUser]);

  // Once someone is signed in, register this phone for push notifications (once per person).
  const registeredFor = useRef<number | null>(null);
  useEffect(() => {
    if (!currentUser || !token || registeredFor.current === currentUser.id) return;
    registeredFor.current = currentUser.id;
    registerForPush().then(async (expoToken) => {
      if (!expoToken) return;
      pushToken.current = expoToken;
      try {
        await apiFetch("/api/push-token/", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token: expoToken, platform: Platform.OS }),
        });
      } catch (error) {
        console.warn("Could not register the push token", error);
      }
    });
  }, [currentUser, token, apiFetch]);

  const value = useMemo(
    () => ({
      token,
      refreshToken,
      currentUser,
      loading,
      login,
      fetchSocialProviders,
      socialLogin,
      logout,
      apiFetch,
      refreshCurrentUser,
    }),
    [token, refreshToken, currentUser, loading, login, fetchSocialProviders, socialLogin, logout, apiFetch, refreshCurrentUser]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};

export const useAuth = () => useContext(AuthContext);

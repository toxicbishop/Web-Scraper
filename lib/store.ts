import { create } from "zustand";

interface AuthStore {
  token: string | null;
  setToken: (t: string) => void;
  clearToken: () => void;
}

export const useAuthStore = create<AuthStore>((set) => ({
  token: null,
  setToken: (t) => {
    localStorage.setItem("scraper_token", t);
    set({ token: t });
  },
  clearToken: () => {
    localStorage.removeItem("scraper_token");
    set({ token: null });
  },
}));

// Zustand uses the initial state for server rendering and React hydration.
// Restore the browser session separately so both first renders agree.
if (typeof window !== "undefined") {
  useAuthStore.setState({ token: localStorage.getItem("scraper_token") });
  window.addEventListener("storage", event => {
    if (event.key === "scraper_token" || event.key === null) {
      useAuthStore.setState({ token: localStorage.getItem("scraper_token") });
    }
  });
}

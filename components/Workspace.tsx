"use client";
import { createContext, useContext, type ReactNode } from "react";
import { getProfile, type Profile } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useResource } from "@/lib/useResource";

const AccountContext = createContext<{ profile?: Profile; error?: string; refresh: () => void }>({
  refresh: () => {},
});

export const useAccount = () => useContext(AccountContext);

function Session({ children }: { children: ReactNode }) {
  const token = useAuthStore(s => s.token);
  const { value, error, refresh } = useResource(getProfile, !!token, 60000);
  return <AccountContext.Provider value={{ profile: value, error, refresh }}>
    {children}
  </AccountContext.Provider>;
}

export default function Workspace({ children }: { children: ReactNode }) {
  const token = useAuthStore(s => s.token);
  // Discard cached data and unsaved forms whenever the signed-in account changes.
  return <Session key={token} >{children}</Session>;
}

"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { getErrorMessage, login } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { Header, Icon, Notice } from "@/components/Console";

export default function AuthPage() {
  const { token, setToken, clearToken } = useAuthStore();
  const router = useRouter();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      setToken(await login(String(data.get("username")), String(data.get("password"))));
      router.push("/dashboard");
    } catch (err) { setError(getErrorMessage(err, "Sign-in failed.")); }
    finally { setBusy(false); }
  }

  return <div className="auth-wrap">
    <Header title="Sign in" description="Access your scraping workspace." />
    <form method="post" onSubmit={submit} className="panel padded stack">
      {token && <div className="bar"><Link href="/dashboard" className="link">Dashboard</Link>
        <button className="btn" type="button" onClick={clearToken}>Sign out</button></div>}
      <label>Username<input name="username" placeholder="username" autoComplete="username" required /></label>
      <label>Password<input name="password" type="password" placeholder="password" autoComplete="current-password" required /></label>
      <Notice error={error} />
      <button className="btn primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"} <Icon name="arrow" /></button>
    </form>
  </div>;
}

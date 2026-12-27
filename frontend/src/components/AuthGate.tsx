import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";

import { fetchAuthStatus, signIn, type SignInResult } from "../api/authClient";
import { LocaleProvider, useLocale } from "../i18n";

type GateState = "checking" | "open" | "closed" | "unreachable";

/** Asks for the password on a self-hosted server. The desktop version passes straight through. */
export function AuthGate({ children }: { readonly children: ReactNode }) {
  const [state, setState] = useState<GateState>("checking");

  const check = useCallback(async (): Promise<void> => {
    try {
      const status = await fetchAuthStatus();
      setState(status.required && !status.signedIn ? "closed" : "open");
    } catch {
      // An open app has its own connection messages; only the first check needs one here.
      setState((current) => (current === "open" ? current : "unreachable"));
    }
  }, []);

  useEffect(() => {
    void check();
    // A session can end while the tab is in the background.
    const onVisible = (): void => {
      if (document.visibilityState === "visible") {
        void check();
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [check]);

  if (state === "checking") {
    return null;
  }
  if (state === "closed") {
    return (
      <LocaleProvider>
        <SignInScreen onSignedIn={() => setState("open")} />
      </LocaleProvider>
    );
  }
  // Unreachable: the app itself explains that the server does not answer.
  return children;
}

function SignInScreen({ onSignedIn }: { readonly onSignedIn: () => void }) {
  const { tx } = useLocale();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Exclude<SignInResult, "ok"> | null>(null);

  const submit = async (event: FormEvent): Promise<void> => {
    event.preventDefault();
    setBusy(true);
    const result = await signIn(password);
    setBusy(false);
    if (result === "ok") {
      onSignedIn();
      return;
    }
    setProblem(result);
  };

  const messages: Record<Exclude<SignInResult, "ok">, string> = {
    wrong: tx("Parola yanlış.", "Wrong password."),
    wait: tx(
      "Çok fazla deneme yapıldı. Bir dakika sonra yeniden dene.",
      "Too many attempts. Try again in a minute.",
    ),
    failed: tx("Sunucuya ulaşılamadı.", "The server did not answer."),
  };

  return (
    <main className="sign-in">
      <form className="sign-in-form" onSubmit={(event) => void submit(event)}>
        <img className="on-light" src="/brand/logo-light.svg" alt="FarenAI" height={32} />
        <img className="on-dark" src="/brand/logo-dark.svg" alt="FarenAI" height={32} />
        <h1>{tx("Giriş yap", "Sign in")}</h1>
        <div className="field">
          <label htmlFor="sign-in-password">{tx("Parola", "Password")}</label>
          <input
            id="sign-in-password"
            type="password"
            autoComplete="current-password"
            autoFocus
            required
            value={password}
            aria-invalid={problem === "wrong"}
            aria-describedby="sign-in-problem"
            onChange={(event) => setPassword(event.target.value)}
          />
        </div>
        <p id="sign-in-problem" role="alert">
          {problem === null ? null : messages[problem]}
        </p>
        <button type="submit" className="btn primary" disabled={busy || password === ""}>
          {tx("Giriş yap", "Sign in")}
        </button>
      </form>
    </main>
  );
}

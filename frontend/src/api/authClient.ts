export interface AuthStatus {
  /** False in the desktop version, which has no password. */
  readonly required: boolean;
  readonly signedIn: boolean;
}

export type SignInResult = "ok" | "wrong" | "wait" | "failed";

const JSON_HEADERS = { "Content-Type": "application/json" };

export async function fetchAuthStatus(): Promise<AuthStatus> {
  const response = await fetch("/api/auth/status");
  if (!response.ok) {
    throw new Error(`Sign-in status answered ${response.status}`);
  }
  const raw = (await response.json()) as { required?: unknown; signed_in?: unknown };
  return { required: raw.required === true, signedIn: raw.signed_in === true };
}

export async function signIn(password: string): Promise<SignInResult> {
  try {
    const response = await fetch("/api/auth/sign-in", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ password }),
    });
    if (response.ok) {
      return "ok";
    }
    return response.status === 403 ? "wrong" : response.status === 429 ? "wait" : "failed";
  } catch {
    return "failed";
  }
}

export async function signOut(): Promise<void> {
  await fetch("/api/auth/sign-out", { method: "POST", headers: JSON_HEADERS, body: "{}" });
}

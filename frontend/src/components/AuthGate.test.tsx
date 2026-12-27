import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AuthGate } from "./AuthGate";

function answer(status: number, body?: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), { status });
}

function stubFetch(status: unknown, ...signIns: Response[]) {
  const mock = vi.fn((url: string) =>
    Promise.resolve(url === "/api/auth/status" ? answer(200, status) : signIns.shift()!),
  );
  vi.stubGlobal("fetch", mock);
  return mock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AuthGate", () => {
  it("opens the desktop version without asking", async () => {
    stubFetch({ required: false, signed_in: true });
    render(<AuthGate>app</AuthGate>);
    expect(await screen.findByText("app")).toBeInTheDocument();
  });

  it("asks for the password, explains a wrong one and then opens", async () => {
    const mock = stubFetch(
      { required: true, signed_in: false },
      answer(403),
      answer(429),
      answer(204),
    );
    render(<AuthGate>app</AuthGate>);
    const input = await screen.findByLabelText("Parola");
    expect(screen.queryByText("app")).toBeNull();
    const button = screen.getByRole("button", { name: "Giriş yap" });

    fireEvent.change(input, { target: { value: "guess" } });
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Parola yanlış."));
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Çok fazla"));
    fireEvent.click(button);
    expect(await screen.findByText("app")).toBeInTheDocument();
    expect(mock).toHaveBeenLastCalledWith(
      "/api/auth/sign-in",
      expect.objectContaining({ body: JSON.stringify({ password: "guess" }) }),
    );
  });

  it("asks again when the session ended in the background", async () => {
    stubFetch({ required: true, signed_in: true });
    render(<AuthGate>app</AuthGate>);
    await screen.findByText("app");
    stubFetch({ required: true, signed_in: false });
    fireEvent(document, new Event("visibilitychange"));
    expect(await screen.findByLabelText("Parola")).toBeInTheDocument();
  });

  it("lets the app report an unreachable server", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("offline"))));
    render(<AuthGate>app</AuthGate>);
    expect(await screen.findByText("app")).toBeInTheDocument();
  });
});

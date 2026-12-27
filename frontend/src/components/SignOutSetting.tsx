import { useEffect, useState } from "react";

import { fetchAuthStatus, signOut } from "../api/authClient";
import { useLocale } from "../i18n";

/** Shown only on a self-hosted server, where a session exists to end. */
export function SignOutSetting() {
  const { tx } = useLocale();
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    let active = true;
    fetchAuthStatus().then(
      (status) => {
        if (active) {
          setVisible(status.required);
        }
      },
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, []);

  if (!visible) {
    return null;
  }
  return (
    <section className="setting-row">
      <div className="setting-text">
        <h2 className="setting-name">{tx("Oturum", "Session")}</h2>
        <p className="setting-hint">
          {tx(
            "Bu tarayıcıdaki oturumu kapatır. Kontroller sunucuda sürer.",
            "Signs this browser out. Checks keep running on the server.",
          )}
        </p>
      </div>
      <button
        type="button"
        className="btn quiet"
        onClick={() => void signOut().finally(() => window.location.reload())}
      >
        {tx("Çıkış yap", "Sign out")}
      </button>
    </section>
  );
}

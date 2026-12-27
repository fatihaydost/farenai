import { useId, useState } from "react";

import { useLocale } from "../i18n";
import { canNotify, isNotifyOn, setNotify } from "../lib/desktopNotify";

export function NotificationSetting() {
  const { tx } = useLocale();
  const inputId = useId();
  const [isOn, setIsOn] = useState(isNotifyOn);
  const [isBlocked, setIsBlocked] = useState(false);

  if (!canNotify()) {
    return null;
  }
  return (
    <section className="setting-row">
      <label className="setting-text" htmlFor={inputId}>
        <span className="setting-name">{tx("Masaüstü bildirimi", "Desktop notifications")}</span>
        <span className="setting-hint">
          {isBlocked
            ? tx(
                "Tarayıcınız bildirimlere izin vermiyor. İzni adres çubuğundaki site ayarlarından açın.",
                "Your browser blocks notifications. Allow them in the site settings next to the address.",
              )
            : tx(
                "FarenAI başka bir sekmenin arkasındayken yeni uyarıyı gösterir.",
                "Shows a new alert while FarenAI is behind another tab.",
              )}
        </span>
      </label>
      <input
        id={inputId}
        name="desktop-notifications"
        type="checkbox"
        className="switch-input"
        checked={isOn}
        onChange={(event) => {
          const wanted = event.target.checked;
          void setNotify(wanted).then((active) => {
            setIsOn(active);
            setIsBlocked(wanted && !active);
          });
        }}
      />
    </section>
  );
}

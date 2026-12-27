const KEY = "faren.notify";

/** Browsers on Android have the API but throw when a page creates a notification itself. */
export function canNotify(): boolean {
  return (
    typeof window !== "undefined" &&
    "Notification" in window &&
    !/Android/i.test(window.navigator.userAgent)
  );
}

export function isNotifyOn(): boolean {
  try {
    return (
      canNotify() &&
      Notification.permission === "granted" &&
      window.localStorage.getItem(KEY) === "on"
    );
  } catch {
    return false;
  }
}

/** Turn desktop notifications on or off; resolves to what is in force afterwards. */
export async function setNotify(on: boolean): Promise<boolean> {
  if (on && canNotify() && Notification.permission !== "granted") {
    await Notification.requestPermission();
  }
  try {
    window.localStorage.setItem(KEY, on ? "on" : "off");
  } catch {
    return false;
  }
  return isNotifyOn();
}

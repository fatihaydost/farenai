const KEY = "faren.notify";

export function canNotify(): boolean {
  return typeof window !== "undefined" && "Notification" in window;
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

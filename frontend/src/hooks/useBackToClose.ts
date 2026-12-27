import { useEffect, useRef } from "react";

interface CloseWatcherLike {
  onclose: (() => void) | null;
  destroy(): void;
}

/**
 * Lets the phone's Back close what lies over the page instead of leaving the page. Browsers
 * without `CloseWatcher` keep their usual Back, and the page's own close button still works.
 */
export function useBackToClose(isOpen: boolean, onClose: () => void): void {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    const Watcher = (window as { CloseWatcher?: new () => CloseWatcherLike }).CloseWatcher;
    if (!isOpen || Watcher === undefined) {
      return;
    }
    const watcher = new Watcher();
    watcher.onclose = () => closeRef.current();
    return () => {
      watcher.onclose = null;
      watcher.destroy();
    };
  }, [isOpen]);
}

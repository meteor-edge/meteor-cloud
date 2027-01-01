import { useEffect, useRef, type RefObject } from "react";

/**
 * The keyboard in a modal: the focus moves in (to data-autofocus, else the box itself), Tab stays
 * inside, Escape closes (not while ``busy``), and the focus returns to where it was.
 */
export function useModal(onClose: () => void, busy = false): RefObject<HTMLDivElement | null> {
  const box = useRef<HTMLDivElement>(null);
  const escape = useRef<(() => void) | null>(null);
  useEffect(() => {
    escape.current = busy ? null : onClose;
  });
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    (box.current?.querySelector<HTMLElement>("[data-autofocus]") ?? box.current)?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        const at = event.target;
        // Escape empties a search field first, and ends a word that is being composed.
        const clears = at instanceof HTMLInputElement && at.type === "search" && at.value !== "";
        if (!event.defaultPrevented && !event.isComposing && !clears) escape.current?.();
      }
      if (event.key !== "Tab" || !box.current) return;
      const stops = box.current.querySelectorAll<HTMLElement>(
        "a[href], button:not(:disabled), input:not(:disabled), select, textarea, summary, [tabindex='0']",
      );
      const edge = event.shiftKey ? stops[0] : stops[stops.length - 1];
      const at = document.activeElement;
      // At first the box itself has the focus, before its first stop.
      if (stops.length && (at === edge || at === box.current || !box.current.contains(at))) {
        event.preventDefault();
        (event.shiftKey ? stops[stops.length - 1] : stops[0]).focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      before?.focus?.();
    };
  }, []);
  return box;
}

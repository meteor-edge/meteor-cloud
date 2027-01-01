import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { MoreHorizontal } from "lucide-react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export type MenuItem = {
  label: string;
  /** Opens a page; else ``onSelect`` runs. */
  to?: string;
  onSelect?: () => void;
  destructive?: boolean;
};

/** The less used actions of a row behind one button. Renders nothing without items. */
export function Menu({ label, items }: { label: string; items: MenuItem[] }) {
  const [at, setAt] = useState<{ top: number; right: number } | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const open = at !== null;

  useEffect(() => {
    if (!open) return;
    list.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    const close = () => setAt(null);
    const outside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!list.current?.contains(target) && !trigger.current?.contains(target)) close();
    };
    document.addEventListener("mousedown", outside);
    // The menu is placed on the screen, so it does not follow the row.
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("mousedown", outside);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  if (items.length === 0) return null;

  function toggle() {
    const box = trigger.current?.getBoundingClientRect();
    if (open || !box) {
      setAt(null);
      return;
    }
    // Above the button when there is no room below it.
    const height = items.length * 36 + 10;
    const below = box.bottom + 4;
    const top = below + height > window.innerHeight ? Math.max(4, box.top - height - 4) : below;
    setAt({ top, right: document.documentElement.clientWidth - box.right });
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.stopPropagation();
      setAt(null);
      trigger.current?.focus();
      return;
    }
    if (event.key === "Tab") {
      // Tab goes on from the row: the menu itself is at the end of the page.
      trigger.current?.focus();
      setAt(null);
      return;
    }
    const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const all = [...(list.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? [])];
    const now = all.indexOf(document.activeElement as HTMLElement);
    all[(now + step + all.length) % all.length]?.focus();
  }

  const style = (item: MenuItem) =>
    cn(
      "block w-full rounded px-3 py-2 text-left text-sm hover:bg-muted focus:bg-muted focus:outline-none",
      item.destructive && "text-destructive",
    );

  return (
    <>
      <Button
        ref={trigger}
        type="button"
        variant="ghost"
        size="sm"
        className="h-8 w-8 p-0"
        aria-label={label}
        title="More actions"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggle}
      >
        <MoreHorizontal className="h-4 w-4" aria-hidden />
      </Button>
      {/* On the page itself: a blurred card would place it relative to the card. */}
      {at &&
        createPortal(
          <div
            ref={list}
            role="menu"
            aria-label={label}
            tabIndex={-1}
            style={at}
            className="fixed z-40 min-w-[10rem] rounded-md border border-border bg-card p-1 shadow-lg"
            onKeyDown={onKeyDown}
          >
            {items.map((item) =>
              item.to ? (
                <Link
                  key={item.label}
                  role="menuitem"
                  tabIndex={-1}
                  to={item.to}
                  className={style(item)}
                >
                  {item.label}
                </Link>
              ) : (
                <button
                  key={item.label}
                  type="button"
                  role="menuitem"
                  tabIndex={-1}
                  className={style(item)}
                  onClick={() => {
                    // Before the dialog opens, so that it hands the focus back here.
                    trigger.current?.focus();
                    setAt(null);
                    item.onSelect?.();
                  }}
                >
                  {item.label}
                </button>
              ),
            )}
          </div>,
          document.body,
        )}
    </>
  );
}

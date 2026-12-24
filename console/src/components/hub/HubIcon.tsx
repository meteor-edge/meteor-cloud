import { cn } from "@/lib/utils";

/** A catalog icon on a light tile: icons draw in their own colors or in black (currentColor). */
export function HubIcon({ src, className }: { src: string; className?: string }) {
  return (
    <span
      className={cn(
        "flex shrink-0 items-center justify-center rounded-lg bg-white p-2 text-black",
        className,
      )}
    >
      <img src={src} alt="" className="h-full w-full" />
    </span>
  );
}

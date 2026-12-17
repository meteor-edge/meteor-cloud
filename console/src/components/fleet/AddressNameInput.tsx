import { Input } from "@/components/ui/input";

type Props = {
  value: string;
  onChange: (value: string) => void;
  /** What follows the name: "-k7m2x.example.com". */
  suffix: string;
};

/** The one thing to choose in an app's public address: the name in front of the public ID. */
export function AddressNameInput({ value, onChange, suffix }: Props) {
  return (
    <div className="flex flex-wrap items-center gap-1">
      <Input
        aria-label="Name in the address"
        className="h-8 max-w-[12rem] font-mono text-xs"
        placeholder="shop"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <span className="break-all font-mono text-xs text-muted-foreground">{suffix}</span>
    </div>
  );
}

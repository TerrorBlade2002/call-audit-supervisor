import { useEffect, useRef, useState } from "react";

export interface HeaderMenuItem {
  label: string;
  hint?: string;
  onClick: () => void;
}

/**
 * A header button that opens a short menu. Groups related destinations (the builders, the
 * admin tools) under one button each, so the header stays on one line at laptop widths.
 */
export function HeaderMenu({ label, items }: { label: string; items: HeaderMenuItem[] }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  return (
    <div ref={ref} className="relative">
      <button
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="rounded-lg border border-white/50 bg-white/40 px-2.5 py-1 hover:bg-white/70"
      >
        {label} ▾
      </button>
      {open && (
        <div
          role="menu"
          className="absolute right-0 z-50 mt-1 w-64 overflow-hidden rounded-xl border border-gray-200 bg-white py-1 shadow-2xl"
        >
          {items.map((item) => (
            <button
              key={item.label}
              role="menuitem"
              onClick={() => {
                setOpen(false);
                item.onClick();
              }}
              className="block w-full px-3 py-2 text-left hover:bg-gray-50"
            >
              <span className="block text-sm font-medium text-ink">{item.label}</span>
              {item.hint && <span className="block text-xs text-gray-500">{item.hint}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

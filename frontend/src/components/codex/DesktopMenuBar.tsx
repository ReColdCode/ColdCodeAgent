import { Maximize2, Minus, X } from "lucide-react";
import type { ReactNode } from "react";

function WindowButton({ label, children }: { label: string; children: ReactNode }) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      className="flex h-8 w-8 items-center justify-center rounded-md text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
    >
      {children}
    </button>
  );
}

export function DesktopMenuBar() {
  return (
    <header className="flex h-11 shrink-0 items-center justify-between bg-[var(--chrome-bg)] px-2 text-sm text-[var(--muted)]">
      <div className="h-full flex-1" />
      <div className="flex items-center gap-2">
        <WindowButton label="最小化窗口">
          <Minus size={16} />
        </WindowButton>
        <WindowButton label="最大化窗口">
          <Maximize2 size={14} />
        </WindowButton>
        <WindowButton label="关闭窗口">
          <X size={17} />
        </WindowButton>
      </div>
    </header>
  );
}

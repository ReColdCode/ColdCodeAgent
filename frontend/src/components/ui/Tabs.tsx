import type { ReactNode } from "react";

interface TabOption<T extends string> {
  value: T;
  label: string;
  icon?: ReactNode;
}

interface TabsProps<T extends string> {
  value: T;
  options: TabOption<T>[];
  onChange: (value: T) => void;
}

export function Tabs<T extends string>({ value, options, onChange }: TabsProps<T>) {
  return (
    <div className="flex gap-1 rounded-md bg-surface-950 p-1">
      {options.map((option) => (
        <button
          key={option.value}
          onClick={() => onChange(option.value)}
          className={`flex h-8 flex-1 items-center justify-center gap-1 rounded px-2 text-xs transition ${
            value === option.value
              ? "bg-surface-800 text-white shadow-panel"
              : "text-slate-400 hover:bg-surface-850 hover:text-slate-100"
          }`}
        >
          {option.icon}
          <span className="hidden sm:inline">{option.label}</span>
        </button>
      ))}
    </div>
  );
}

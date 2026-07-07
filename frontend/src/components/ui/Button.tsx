import type { ButtonHTMLAttributes, ReactNode } from "react";

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  icon?: ReactNode;
}

const variants = {
  primary: "bg-accent-500 text-surface-950 hover:bg-accent-600",
  secondary: "bg-surface-800 text-slate-100 hover:bg-surface-700",
  ghost: "bg-transparent text-slate-300 hover:bg-surface-800",
  danger: "bg-rose-500/15 text-rose-200 hover:bg-rose-500/25",
};

export function Button({ className = "", variant = "secondary", icon, children, ...props }: ButtonProps) {
  return (
    <button
      className={`inline-flex h-9 items-center justify-center gap-2 rounded-md px-3 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${variants[variant]} ${className}`}
      {...props}
    >
      {icon}
      {children}
    </button>
  );
}

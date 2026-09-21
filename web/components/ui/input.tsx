import type { InputHTMLAttributes } from "react";

export function Input({ className = "", ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={`rounded-md border border-zinc-300 px-3 py-1.5 text-sm outline-none focus:border-zinc-900 ${className}`}
      {...rest}
    />
  );
}

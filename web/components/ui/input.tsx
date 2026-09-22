import type { InputHTMLAttributes, TextareaHTMLAttributes } from "react";

const FIELD =
  "rounded-lg border border-line bg-surface px-3 text-sm text-text placeholder:text-muted outline-none transition focus:border-accent focus:ring-2 focus:ring-accent/20";

export function Input({ className = "", ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={`h-9 ${FIELD} ${className}`} {...rest} />;
}

export function Textarea({ className = "", ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={`py-2 ${FIELD} ${className}`} {...rest} />;
}

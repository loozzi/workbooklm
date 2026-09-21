import type { ReactNode } from "react";
import type { Metadata } from "next";
import "./globals.css";
import { TokenProvider } from "@/lib/token-store";
import { TokenBar } from "@/components/token-bar";

export const metadata: Metadata = { title: "WorkbookLM (mocktest)" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-zinc-50 text-zinc-900">
        <TokenProvider>
          <TokenBar />
          <main className="mx-auto max-w-5xl p-4">{children}</main>
        </TokenProvider>
      </body>
    </html>
  );
}

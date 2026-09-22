import type { ReactNode } from "react";
import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";
import "./globals.css";
import { TokenProvider } from "@/lib/token-store";
import { AppHeader } from "@/components/app-header";

// Inter rather than Geist: Geist ships no Vietnamese subset, and sources and
// answers here are routinely Vietnamese — diacritics fell back to a system
// font mid-word.
const inter = Inter({ subsets: ["latin", "vietnamese"], variable: "--font-inter", display: "swap" });
const mono = JetBrains_Mono({ subsets: ["latin", "vietnamese"], variable: "--font-jetbrains", display: "swap" });

export const metadata: Metadata = { title: "WorkbookLM" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    // suppressHydrationWarning: browser extensions (dark-mode, grammar checkers)
    // add classes to <html> before React hydrates. It covers this element's own
    // attributes only — a real mismatch anywhere below still reports.
    <html lang="en" className={`${inter.variable} ${mono.variable}`} suppressHydrationWarning>
      <body className="min-h-dvh font-sans antialiased">
        <TokenProvider>
          <AppHeader />
          {children}
        </TokenProvider>
      </body>
    </html>
  );
}

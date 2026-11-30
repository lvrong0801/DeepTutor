"use client";

import type { ReactNode } from "react";
import { NuqsAdapter } from "nuqs/adapters/next/app";
import { Toaster } from "sonner";
import "./testlab.css";

import { LanguageProvider } from "@/features/testlab/legacy/providers/LanguageProvider";
import { AuthProvider } from "@/features/testlab/legacy/providers/AuthProvider";
import { AIChatPanelProvider } from "@/features/testlab/legacy/providers/AIChatPanelProvider";

/**
 * Test platform shell.
 *
 * The pages under /testlab are the original ai-automatic-test-platform UI,
 * imported verbatim (see features/testlab/legacy). They expect the providers
 * that used to live in that app's root layout — language dictionary, auth
 * session, URL-state adapter and the floating AI panel — so we mount them
 * here instead of in DeepTutor's global layout: nothing outside /testlab
 * pays for them, and the platform keeps its own scroll/height behaviour.
 */
export default function TestlabSectionLayout({ children }: { children: ReactNode }) {
  return (
    <LanguageProvider>
      <AuthProvider>
        <NuqsAdapter>
          <AIChatPanelProvider>
            <div className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-background">
              {children}
            </div>
          </AIChatPanelProvider>
          <Toaster position="top-center" richColors />
        </NuqsAdapter>
      </AuthProvider>
    </LanguageProvider>
  );
}

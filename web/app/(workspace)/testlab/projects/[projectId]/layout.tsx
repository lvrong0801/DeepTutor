"use client";

import { MainLayout } from "@/features/testlab/legacy/components/layout";

export default function ProjectLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return <MainLayout>{children}</MainLayout>;
}

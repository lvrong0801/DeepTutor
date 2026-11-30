"use client";

import dynamic from "next/dynamic";
import { PageLoading } from "@/features/testlab/legacy/components/ui/page-loading";

export const LazyAIChatContainer = dynamic(
  () => import("./AIChatContainer").then((mod) => mod.AIChatContainer),
  {
    ssr: false,
    loading: () => <PageLoading text="AI 助手加载中..." fullHeight={false} />,
  }
);

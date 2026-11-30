"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { CategoryReport } from "@/features/testlab/legacy/components/reports/category-report";

export default function AndroidTestsReportsPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold">APP 测试报告</h2>
        <p className="text-sm text-muted-foreground">APP 测试场景的运行统计与最近记录</p>
      </div>
      <CategoryReport projectId={projectId} category="app" />
    </div>
  );
}

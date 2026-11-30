"use client";

import { ProjectsHome } from "@/features/testlab/ProjectsHome";
import { MainLayout } from "@/features/testlab/legacy/components/layout";

/**
 * /testlab/projects —— 项目管理首页。
 *
 * 原版这一页只有一个 AI 助手对话区，项目增删改查藏在侧栏里；
 * 按需求整体移除 AI 助手，改为借鉴开源项目管理后台的完整管理页
 * （统计 + 搜索排序 + 项目卡片 + 增删改查），见 features/testlab/ProjectsHome。
 */
export default function ProjectsPage() {
  return (
    <MainLayout title="项目管理">
      <ProjectsHome />
    </MainLayout>
  );
}

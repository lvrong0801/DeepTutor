"use client";

/**
 * 主页侧栏「聊天」正下方的「＋ 新对话」行。
 *
 * 原本这个入口在侧栏左下角(SidebarShell 的 dt-sidebar-footer)写死渲染;
 * 用户要求挪到更顺手的「聊天」下面,跟「聊天」一行贴着,所以抽成独立组件,
 * 由 WorkspaceSidebar 通过 chatActionSlot 传给 CategoryBody 渲染。
 *
 * 交互与旧入口完全一致:点击 = onNewChat()(挑一个新草稿)+ 路由到 /chat。
 * 样式复用 CategoryBody 其它行的 NavigationRow 风格,视觉上一致。
 */

import { SquarePen } from "lucide-react";
import { useRouter } from "next/navigation";
import { navigateTask } from "@/lib/workspace-scope";
import { useSidebarDrawer } from "@/components/layout/AppShell";

interface NewChatRowProps {
  onNewChat: () => void;
}

export function NewChatRow({ onNewChat }: NewChatRowProps) {
  const router = useRouter();
  const drawer = useSidebarDrawer();

  const handle = (event: React.MouseEvent<HTMLButtonElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button === 1) return;
    event.preventDefault();
    drawer?.close();
    onNewChat();
    navigateTask("/chat", router.push);
  };

  return (
    <button
      type="button"
      onClick={handle}
      aria-label="新对话"
      className="flex min-h-8 w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px] text-foreground/85 transition-colors hover:bg-background/60 hover:text-[var(--foreground)]"
    >
      <SquarePen size={15} strokeWidth={1.7} className="shrink-0" />
      <span className="min-w-0 flex-1 truncate text-left">新对话</span>
    </button>
  );
}

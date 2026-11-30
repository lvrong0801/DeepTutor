"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Settings } from "lucide-react";
import { useEffect, useState } from "react";
import { fetchAuthStatus } from "@/lib/auth";
import Tooltip from "@/shared/ui/Tooltip";

interface SystemManageLinkProps {
  collapsed?: boolean;
}

/**
 * 主页左下角的「系统管理」入口。
 *
 * RBAC Phase-C:把原来 testlab 项目内的「项目成员」入口搬到基座主页左下
 * 角,统一指向平台级的 /admin/users。与 `AdminLink` 的差异:
 *
 *   - AdminLink     仅平台 admin 可见,属于管理员专属入口;
 *   - SystemManage  所有能正常获取 auth status 的用户都可见(auth_disabled
 *                   的开发环境也算)。/admin 路由自身已有权限门,非 admin
 *                   用户即使点进去也会被服务端拒绝/重定向,前端不复制业
 *                   务规则。
 */
export function SystemManageLink({ collapsed = false }: SystemManageLinkProps) {
  const pathname = usePathname();
  // 仅区分「后端可达」与「后端不可达」,不把 enabled / authenticated 当作渲
  // 染条件,否则在 auth_disabled=True 的开发环境会整条入口消失。
  const [reachable, setReachable] = useState<boolean | null>(null);

  useEffect(() => {
    fetchAuthStatus()
      .then(() => setReachable(true))
      .catch(() => setReachable(false));
  }, []);

  if (reachable !== true) return null;

  const active = pathname.startsWith("/admin");

  if (collapsed) {
    return (
      <Tooltip label="系统管理" side="right">
        <Link
          href="/admin/users"
          aria-label="系统管理"
          className={`dt-nav-icon ${
            active ? "bg-[var(--primary)]/10 text-[var(--primary)]" : ""
          }`}
        >
          <Settings size={17} strokeWidth={1.6} />
        </Link>
      </Tooltip>
    );
  }

  return (
    <Tooltip label="用户、角色、权限" side="top">
      <Link
        href="/admin/users"
        aria-current={active ? "page" : undefined}
        className={`flex min-h-9 w-full items-center gap-2 rounded-md px-3 py-2 text-[13.5px] transition-colors ${
          active
            ? "bg-[var(--accent)] font-medium text-[var(--foreground)]"
            : "text-foreground/85 hover:bg-background/60 hover:text-[var(--foreground)]"
        }`}
      >
        <Settings size={16} strokeWidth={1.7} className="shrink-0" />
        <span className="min-w-0 flex-1 truncate">系统管理</span>
      </Link>
    </Tooltip>
  );
}

"use client";

import * as React from "react";

interface HeaderProps {
  title?: string;
  children?: React.ReactNode;
}

/**
 * Testlab top header — right-side utilities (通知/帮助/语言/用户菜单) are
 * intentionally ABSENT since 2026-11-11: identical functions already live in the
 * DeepTutor outer shell's top bar; showing them here twice confused users.
 * If you "need" one, wire it in the shell, not here.
 */
export function Header({ title, children }: HeaderProps) {
  return (
    <header className="flex h-12 shrink-0 items-center justify-between overflow-hidden border-b bg-card px-4 2xl:h-14 2xl:px-6">
      <div className="flex min-w-0 items-center gap-4 [&_h1]:truncate [&_h1]:text-base 2xl:[&_h1]:text-lg">
        {title && <h1 className="text-lg font-semibold">{title}</h1>}
        {children}
      </div>
    </header>
  );
}


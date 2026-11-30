import type { Metadata, Viewport } from "next";
// NOTE(build-offline): 本机网络无法访问 fonts.googleapis.com (GFW SNI 干扰 +
// 无代理可达), next/font/google 在 webpack 编译期会拉字体 CSS 导致 build fail。
// 临时改用 system font fallback 让 build 通过; 网络可用时回滚本段并恢复下方
// 被注释的 Geist/Lora。TODO(fonts): revert after Google Fonts reachable.
// import { Geist, Lora } from "next/font/google";
import "./globals.css";
import "@/features/ui-layout/classic/classic.css";
import "@/features/ui-layout/modern/modern.css";
import ThemeScript from "@/components/ThemeScript";
import { NextDevToolsIconPatch } from "@/components/dev/NextDevToolsIconPatch";
import ToastViewport from "@/components/common/ToastViewport";
import MotionProvider from "@/components/common/MotionProvider";
import SettingsReturnTracker from "@/components/settings/SettingsReturnTracker";
import { WorkspaceNavigation } from "@/components/workspaces/WorkspaceNavigation";
import { AppShellProvider } from "@/context/AppShellContext";
import { I18nClientBridge } from "@/i18n/I18nClientBridge";

// Geist matches the public site (deeptutor.info) and stays crisp at the
// small UI sizes the composer/toolbars use, unlike the rounder Jakarta.
// const fontSans = Geist({
//   subsets: ["latin"],
//   display: "swap",
//   variable: "--font-sans",
// });
//
// const fontSerif = Lora({
//   subsets: ["latin"],
//   display: "swap",
//   variable: "--font-serif",
// });

// Offline-fallback: 用 system-ui / system serif 替代 Geist/Lora. CSS 变量保
// 持同名, 下游 globals.css / tailwind 不需要改.
const fontSans = { variable: "--font-sans" } as const;
const fontSerif = { variable: "--font-serif" } as const;

export const viewport: Viewport = { interactiveWidget: "resizes-content" };

export const metadata: Metadata = {
  title: "AITesting",
  description: "Agent-native intelligent testing companion",
  icons: {
    icon: [
      { url: "/brand/favicon-16x16.png", sizes: "16x16", type: "image/png" },
      { url: "/brand/favicon-32x32.png", sizes: "32x32", type: "image/png" },
    ],
    apple: "/brand/apple-touch-icon.png",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      data-scroll-behavior="smooth"
      className={`${fontSans.variable} ${fontSerif.variable}`}
    >
      <head>
        <ThemeScript />
      </head>
      <body
        className="font-sans bg-[var(--background)] text-[var(--foreground)]"
        suppressHydrationWarning
      >
        <AppShellProvider>
          {process.env.NODE_ENV === "development" ? <NextDevToolsIconPatch /> : null}
          <SettingsReturnTracker />
          <WorkspaceNavigation />
          <MotionProvider>
            <I18nClientBridge>{children}</I18nClientBridge>
          </MotionProvider>
          <ToastViewport />
        </AppShellProvider>
      </body>
    </html>
  );
}

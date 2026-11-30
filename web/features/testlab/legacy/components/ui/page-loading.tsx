import { Loader2 } from "lucide-react";

interface PageLoadingProps {
  text?: string;
  fullHeight?: boolean;
}

export function PageLoading({
  text = "页面加载中...",
  fullHeight = true,
}: PageLoadingProps) {
  return (
    <div
      className={
        fullHeight
          ? "flex min-h-[calc(100vh-8rem)] items-center justify-center"
          : "flex h-full min-h-64 items-center justify-center"
      }
    >
      <div className="flex flex-col items-center gap-3 rounded-xl border bg-background/80 px-8 py-6 shadow-sm backdrop-blur">
        <div className="flex h-12 w-12 items-center justify-center rounded-full bg-blue-50 text-blue-600 dark:bg-blue-950/40">
          <Loader2 className="h-6 w-6 animate-spin" />
        </div>
        <div className="text-sm font-medium text-foreground">{text}</div>
        <div className="text-xs text-muted-foreground">正在准备测试工作台</div>
      </div>
    </div>
  );
}

"use client";

import * as React from "react";
import { Loader2, RefreshCw, Server, TriangleAlert } from "lucide-react";

import { Button } from "@/features/testlab/legacy/components/ui/button";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import { gitnexusApi, type GitnexusStatus } from "@/features/testlab/legacy/lib/api/gitnexus";
import { apiFetch, apiUrl } from "@/lib/api";

const STATE_TEXT: Record<string, string> = {
  stopped: "正在准备本地分析服务...",
  installing: "首次运行,正在全局安装 gitnexus(约 1~3 分钟,仅一次)...",
  starting: "正在启动本地分析服务...",
};

// GitNexus SPA 的 LLM 配置 localStorage 键(由 gitnexus-web 的 bundle 决定)。
const GITNEXUS_LLM_SETTINGS_KEY = "gitnexus-llm-settings";

interface PlatformLlmInjection {
  provider: string;
  model: string;
  apiKey: string;
  baseUrl: string;
  binding: string;
  label: string;
}

/**
 * 把主应用 settings 中"当前激活 LLM"翻译成 gitnexus SPA 的 localStorage 形态。
 *
 * gitnexus SPA 启动时会读 `gitnexus-llm-settings`,有则跳过"配置 LLM provider"
 * 引导。我们借同源 iframe 共享 localStorage 的特性,在 iframe 渲染前先在主
* 应用这一侧写一份——SPA 一启动即看到已配置的智能问答。
 *
 * 若主应用未配置激活 LLM(404)或者用户非 admin(403),保持 localStorage 现状
 * 不动,让用户在 SPA 里手动配置。
 */
async function injectPlatformLlmIntoSpaStorage(): Promise<void> {
  try {
    const res = await apiFetch(apiUrl("/api/settings/llm-spa-injection"));
    if (!res.ok) return;
    const data = (await res.json()) as PlatformLlmInjection;
    if (!data?.provider || !data.model) return;
    // Ollama 是唯一不要求 apiKey 的 provider;其他 provider 缺 key 直接跳过
    if (data.provider !== "ollama" && !data.apiKey) return;

    const providerFields: Record<string, unknown> = {
      apiKey: data.apiKey,
      model: data.model,
      temperature: 0.1,
    };
    if (data.baseUrl) {
      providerFields.baseUrl = data.baseUrl;
    }
    // azure-openai 还需 endpoint/deploymentName/apiVersion;SPA 缺 azure 配置
    // 时会回退到不传这些字段,与 settings 内置默认结构兼容。
    const providerMap: Record<string, string> = {
      "azure-openai": "azureOpenAI",
    };
    const providerKey = providerMap[data.provider] ?? data.provider;

    // 读原有 settings merge 保留 activeProvider 之外的字段
    let prev: Record<string, unknown> = {};
    try {
      const raw = window.localStorage.getItem(GITNEXUS_LLM_SETTINGS_KEY);
      if (raw) prev = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      prev = {};
    }

    const next = {
      activeProvider: data.provider,
      mcpServers: prev.mcpServers ?? [],
      intelligentClustering: prev.intelligentClustering ?? false,
      hasSeenClusteringPrompt: prev.hasSeenClusteringPrompt ?? false,
      useSameModelForClustering: prev.useSameModelForClustering ?? true,
      openai: providerKey === "openai" ? providerFields : prev.openai,
      azureOpenAI: providerKey === "azureOpenAI" ? providerFields : prev.azureOpenAI,
      gemini: providerKey === "gemini" ? providerFields : prev.gemini,
      anthropic: providerKey === "anthropic" ? providerFields : prev.anthropic,
      ollama: providerKey === "ollama" ? providerFields : prev.ollama,
      openrouter: providerKey === "openrouter" ? providerFields : prev.openrouter,
      minimax: providerKey === "minimax" ? providerFields : prev.minimax,
      glm: providerKey === "glm" ? providerFields : prev.glm,
    };
    window.localStorage.setItem(GITNEXUS_LLM_SETTINGS_KEY, JSON.stringify(next));
  } catch {
    /* 网络问题或后端未就绪:让 SPA 走默认配置 */
  }
}

export default function FullstackAnalysisPage() {
  const { t } = useLanguage();
  const [status, setStatus] = React.useState<GitnexusStatus | null>(null);
  const timerRef = React.useRef<number | null>(null);

  const stopTimer = React.useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const kick = React.useCallback(async () => {
    stopTimer();
    setStatus(null);
    try {
      setStatus(await gitnexusApi.ensure());
    } catch (e) {
      setStatus({
        state: "error",
        url: "",
        detail: e instanceof Error ? e.message : String(e),
      });
    }
  }, [stopTimer]);

  React.useEffect(() => {
    kick();
    return stopTimer;
  }, [kick, stopTimer]);

  // 服务进入 running 后,先等"主应用 settings LLM 注入 localStorage"完成,
  // 再真正挂 iframe。SPA 加载时会立刻读 gitnexus-llm-settings,要保证这份值
  // 在 SPA JS bundle 执行前已写入同源 localStorage。
  const [llmInjected, setLlmInjected] = React.useState(false);
  React.useEffect(() => {
    let cancelled = false;
    if (status?.state !== "running") {
      setLlmInjected(false);
      return;
    }
    void injectPlatformLlmIntoSpaStorage().finally(() => {
      if (!cancelled) setLlmInjected(true);
    });
    return () => {
      cancelled = true;
    };
  }, [status?.state]);

  React.useEffect(() => {
    if (!status || status.state === "running" || status.state === "error") {
      return;
    }
    timerRef.current = window.setTimeout(async () => {
      try {
        setStatus(await gitnexusApi.status());
      } catch {
        /* 网络抖动时下一轮继续轮询 */
      }
    }, 2500);
    return stopTimer;
  }, [status, stopTimer]);

  if (status?.state === "running") {
    if (!llmInjected) {
      // LLM 注入尚未完成,显示一行简短 loading(一般 <300ms)
      return (
        <div className="-m-6 flex h-full items-center justify-center">
          <Loader2 className="h-4 w-4 animate-spin text-primary" />
        </div>
      );
    }
    return (
      <div className="-m-6 h-full">
        <iframe
          src="/gitnexus-web/index.html"
          className="h-full w-full border-0"
          title={t("nav.fullstackAnalysis")}
          allow="fullscreen"
        />
      </div>
    );
  }

  const isError = status?.state === "error";

  return (
    <div className="-m-6 flex h-full items-center justify-center">
      <div className="flex w-[380px] flex-col items-center rounded-2xl border border-border bg-card px-8 py-10 text-center">
        <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-primary/10 text-primary">
          {isError ? (
            <TriangleAlert className="h-6 w-6 text-destructive" />
          ) : (
            <Server className="h-6 w-6" />
          )}
        </span>
        <p className="mt-4 text-sm font-medium text-foreground">
          {isError ? "本地分析服务启动失败" : "正在准备全栈分析服务"}
        </p>
        <p className="mt-1.5 max-h-40 overflow-y-auto break-all text-xs leading-relaxed text-muted-foreground">
          {isError
            ? status?.detail || "未知错误"
            : STATE_TEXT[status?.state ?? "stopped"] ?? "正在检查服务状态..."}
        </p>
        {isError ? (
          <Button size="sm" className="mt-5" onClick={kick}>
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            重试
          </Button>
        ) : (
          <Loader2 className="mt-5 h-4 w-4 animate-spin text-primary" />
        )}
      </div>
    </div>
  );
}

"use client";

import * as React from "react";
import {
  LayoutGrid,
  Settings2,
  ExternalLink,
  Search,
  Clock,
  Zap,
  ChevronRight,
  RefreshCw,
} from "lucide-react";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Switch } from "@/features/testlab/legacy/components/ui/switch";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/features/testlab/legacy/components/ui/card";
import { GRAFANA_DASHBOARDS, GRAFANA_GROUPS, type GrafanaDashboardMeta } from "@/lib/grafana-dashboards";
import {
  buildGrafanaNativeDashboardUrl,
  getGrafanaConfig,
  type GrafanaConfigResponse,
} from "@/features/testlab/legacy/lib/api/grafana";
import { GrafanaConfigDialog } from "./GrafanaConfigDialog";

interface GrafanaPanelProps {
  projectId: string;
}

const TIME_RANGES = [
  { label: "近 15 分钟", value: "now-15m" },
  { label: "近 30 分钟", value: "now-30m" },
  { label: "近 1 小时", value: "now-1h" },
  { label: "近 3 小时", value: "now-3h" },
  { label: "近 6 小时", value: "now-6h" },
  { label: "近 12 小时", value: "now-12h" },
  { label: "近 24 小时", value: "now-24h" },
  { label: "近 7 天", value: "now-7d" },
];

const REFRESH_OPTIONS = [
  { label: "关闭", value: "" },
  { label: "5s", value: "5s" },
  { label: "10s", value: "10s" },
  { label: "30s", value: "30s" },
  { label: "1m", value: "1m" },
  { label: "5m", value: "5m" },
];

/**
 * Grafana 大屏面板 —— 嵌入式浏览器策略(用户偏好 2026-11-06):
 * 不用 iframe 也不走反代(流式数据/跨域 cookie 在 proxy 里始终不如原生);
 * 点击卡片 = 浏览器新窗口直连原生 Grafana URL,用户首次在该站点登录一次后,
 * 后续跳转全丝滑,数据实时刷新(支持 SSE/流式)完全原生。
 */
export function GrafanaPanel({ projectId: _projectId }: GrafanaPanelProps) {
  const [from, setFrom] = React.useState("now-1h");
  const [refresh, setRefresh] = React.useState("30s");
  const [kiosk, setKiosk] = React.useState(true);
  const [followTheme, setFollowTheme] = React.useState(true);
  const [modelFilter, setModelFilter] = React.useState("");
  const [searchQuery, setSearchQuery] = React.useState("");
  /** 配置对话框开关 */
  const [cfgDialogOpen, setCfgDialogOpen] = React.useState(false);
  /** 已选中的分组(空 = 全部) */
  const [activeGroup, setActiveGroup] = React.useState<string>("");
  /** 当前系统主题(跟随用) */
  const [systemTheme, setSystemTheme] = React.useState<"light" | "dark">("light");
  /** 当前 active 配置(打开新窗口时用它的 base) */
  const [activeCfg, setActiveCfg] = React.useState<GrafanaConfigResponse | null>(null);

  // 跟随系统主题
  React.useEffect(() => {
    if (!followTheme) return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const update = () => {
      const inDocumentDark = document.documentElement.classList.contains("dark");
      setSystemTheme(inDocumentDark || mq.matches ? "dark" : "light");
    };
    update();
    mq.addEventListener("change", update);
    const obs = new MutationObserver(update);
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => {
      mq.removeEventListener("change", update);
      obs.disconnect();
    };
  }, [followTheme]);

  const effectiveTheme = followTheme ? systemTheme : "light";

  // 拉 active 配置,为了拿到 base url 拼原生 dashboard url
  const reloadConfig = React.useCallback(async () => {
    try {
      const cfg = await getGrafanaConfig();
      setActiveCfg(cfg);
    } catch {
      setActiveCfg(null);
    }
  }, []);
  React.useEffect(() => {
    reloadConfig();
  }, [reloadConfig]);

  // 模板变量
  const vars = React.useMemo(() => {
    const v: Record<string, string> = {};
    if (modelFilter.trim()) v.model = modelFilter.trim();
    return v;
  }, [modelFilter]);

  // 过滤后的 dashboards
  const filtered = React.useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return GRAFANA_DASHBOARDS.filter((d) => {
      if (activeGroup && d.group !== activeGroup) return false;
      if (!q) return true;
      return (
        d.title.toLowerCase().includes(q) ||
        d.uid.toLowerCase().includes(q) ||
        d.group.toLowerCase().includes(q)
      );
    });
  }, [searchQuery, activeGroup]);

  // 按 group 分组供展示
  const grouped = React.useMemo(() => {
    const g: Record<string, GrafanaDashboardMeta[]> = {};
    filtered.forEach((d) => {
      (g[d.group] ||= []).push(d);
    });
    return g;
  }, [filtered]);

  const groupsToShow = React.useMemo(() => {
    const keys = Object.keys(grouped);
    // 按 GRAFANA_GROUPS 顺序排,其他的追加到尾
    const ordered = GRAFANA_GROUPS.filter((g) => keys.includes(g));
    const extras = keys.filter((g) => !GRAFANA_GROUPS.includes(g as typeof GRAFANA_GROUPS[number]));
    return [...ordered, ...extras];
  }, [grouped]);

  // 在新窗口打开:直连原生 Grafana,不走 proxy。
  // 首次在该 Grafana 站点需要登录一次(Grafana 默认带"保持登录"会种 cookie);之后所有卡片点开都丝滑。
  const openDashboard = React.useCallback(
    (uid: string) => {
      const base = activeCfg?.active_base;
      if (!base) {
        // 还没保存任何配置 → 引导先配置
        setCfgDialogOpen(true);
        return;
      }
      const url = buildGrafanaNativeDashboardUrl(base, uid, {
        from,
        to: "now",
        refresh,
        kiosk,
        theme: effectiveTheme,
        vars,
      });
      window.open(url, "_blank", "noopener,noreferrer");
    },
    [activeCfg, from, refresh, kiosk, effectiveTheme, vars],
  );

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center gap-3">
          <CardTitle className="flex items-center gap-2">
            <LayoutGrid className="h-5 w-5" />
            Grafana 大屏（{GRAFANA_DASHBOARDS.length} 个 dashboard）
          </CardTitle>
          <Badge variant="outline" className="text-xs">新窗口打开</Badge>
          <Button
            size="sm"
            variant="outline"
            className="ml-auto h-7 text-xs"
            onClick={() => setCfgDialogOpen(true)}
          >
            <Settings2 className="h-3.5 w-3.5 mr-1" />
            配置
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <GrafanaConfigDialog
          open={cfgDialogOpen}
          onOpenChange={setCfgDialogOpen}
          onAuthChange={() => {
            // 配置变化(切换 active 或新建) → 重拉 active_base
            reloadConfig();
          }}
        />

        {/* 控制条 */}
        <div className="flex flex-wrap items-end gap-3 pb-1 border-b">
          <div className="flex-1 min-w-[220px]">
            <Label className="text-xs text-muted-foreground mb-1.5 block">
              <Search className="inline h-3 w-3 mr-1" />
              搜索
            </Label>
            <Input
              placeholder="按标题 / uid / 分组搜索…"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="h-8 text-xs"
            />
          </div>

          <div className="w-[140px]">
            <Label className="text-xs text-muted-foreground mb-1.5 block">
              <Clock className="inline h-3 w-3 mr-1" />
              时间区间
            </Label>
            <Select value={from} onValueChange={setFrom}>
              <SelectTrigger className="h-8">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {TIME_RANGES.map((r) => (
                  <SelectItem key={r.value} value={r.value}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="w-[110px]">
            <Label className="text-xs text-muted-foreground mb-1.5 block">
              <RefreshCw className="inline h-3 w-3 mr-1" />
              自动刷新
            </Label>
            <Select value={refresh} onValueChange={setRefresh}>
              <SelectTrigger className="h-8">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {REFRESH_OPTIONS.map((r) => (
                  <SelectItem key={r.value} value={r.value}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="w-[180px]">
            <Label className="text-xs text-muted-foreground mb-1.5 block">模型过滤(SGLang)</Label>
            <Input
              placeholder="留空 = 全部模型"
              value={modelFilter}
              onChange={(e) => setModelFilter(e.target.value)}
              className="font-mono text-xs h-8"
            />
          </div>

          <div className="flex items-center gap-4">
            <div className="flex items-center gap-2">
              <Switch checked={kiosk} onCheckedChange={setKiosk} id="kiosk" />
              <Label htmlFor="kiosk" className="text-xs">kiosk</Label>
            </div>
            <div className="flex items-center gap-2">
              <Switch checked={followTheme} onCheckedChange={setFollowTheme} id="follow-theme" />
              <Label htmlFor="follow-theme" className="text-xs">跟随主题</Label>
            </div>
          </div>
        </div>

        {/* 分组过滤 chips */}
        <div className="flex flex-wrap gap-1.5">
          <Chip
            active={activeGroup === ""}
            onClick={() => setActiveGroup("")}
            label={`全部 (${GRAFANA_DASHBOARDS.length})`}
          />
          {GRAFANA_GROUPS.map((g) => {
            const count = GRAFANA_DASHBOARDS.filter((d) => d.group === g).length;
            return (
              <Chip
                key={g}
                active={activeGroup === g}
                onClick={() => setActiveGroup(activeGroup === g ? "" : g)}
                label={`${g} (${count})`}
              />
            );
          })}
        </div>

        {/* Dashboard 栅格 */}
        {groupsToShow.length === 0 ? (
          <div className="py-12 text-center text-muted-foreground text-sm">
            {searchQuery ? `没有匹配 "${searchQuery}" 的 dashboard` : "没有 dashboard"}
          </div>
        ) : (
          groupsToShow.map((group) => (
            <div key={group} className="space-y-2">
              <div className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">
                {group}
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {(grouped[group] || []).map((d) => (
                  <DashboardCard
                    key={d.uid}
                    meta={d}
                    onOpen={() => openDashboard(d.uid)}
                  />
                ))}
              </div>
            </div>
          ))
        )}

        <div className="text-[11px] text-muted-foreground pt-2 border-t">
          <Zap className="inline h-3 w-3 mr-1" />
          点击卡片在新窗口打开原生 Grafana;首次在该站点登录一次后,后续跳转全丝滑。
          {activeCfg?.active_base ? (
            <>
              {" "}当前 active:<span className="font-mono">{activeCfg.active_base}</span>
            </>
          ) : (
            <> <span className="text-amber-600">尚未选择 active 配置,请先点"配置"设置。</span></>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

function Chip({
  active, onClick, label,
}: { active: boolean; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`inline-flex items-center px-2.5 py-1 rounded-full text-xs font-medium transition-colors ${
        active
          ? "bg-primary text-primary-foreground"
          : "bg-muted text-muted-foreground hover:bg-muted/80"
      }`}
    >
      {label}
    </button>
  );
}

function DashboardCard({
  meta, onOpen,
}: { meta: GrafanaDashboardMeta; onOpen: () => void }) {
  return (
    <button
      type="button"
      onClick={onOpen}
      className="group relative text-left rounded-lg border border-border bg-card hover:border-primary/60 hover:shadow-md p-3.5 space-y-2 transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex-1 min-w-0">
          <div className="text-sm font-medium leading-tight line-clamp-2 group-hover:text-primary transition-colors">
            {meta.title}
          </div>
          <div className="mt-1 font-mono text-[11px] text-muted-foreground truncate">
            {meta.uid}
          </div>
        </div>
        <div className="shrink-0 p-1.5 rounded text-muted-foreground/50 group-hover:text-primary group-hover:bg-primary/10 transition-colors">
          <ExternalLink className="h-4 w-4" />
        </div>
      </div>

      <div className="flex items-center justify-between text-[11px] text-muted-foreground">
        <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
          {meta.group}
        </Badge>
        <span className="flex items-center gap-1 group-hover:text-primary transition-colors">
          打开
          <ChevronRight className="h-3 w-3 group-hover:translate-x-0.5 transition-transform" />
        </span>
      </div>
    </button>
  );
}

export default GrafanaPanel;

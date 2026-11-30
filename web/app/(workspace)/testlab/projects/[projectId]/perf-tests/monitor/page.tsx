"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  Activity,
  Cpu,
  MemoryStick,
  Thermometer,
  Zap,
  RefreshCw,
  Settings,
  Plus,
  Trash2,
  Play,
  Square,
  Loader2,
  BarChart3,
  TrendingUp,
  LayoutGrid,
} from "lucide-react";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/features/testlab/legacy/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Switch } from "@/features/testlab/legacy/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/features/testlab/legacy/components/ui/table";
import { toast } from "sonner";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/features/testlab/legacy/components/ui/tabs";
import {
  listMonitorConfigs,
  createMonitorConfig,
  updateMonitorConfig,
  deleteMonitorConfig,
  startMonitoring,
  stopMonitoring,
  getMonitoringStatus,
  getMonitorReport,
  type MonitorConfig,
  type MonitorStatus,
  type MonitorReport,
} from "@/features/testlab/legacy/lib/api/gpu-monitor";
import { GrafanaPanel } from "@/features/testlab/legacy/components/monitor/GrafanaPanel";
import { PERF_DOMAINS, type PerfDomain } from "@/features/testlab/perf-domain";

const EMPTY_CONFIG_FORM = {
  name: "",
  api_base_url: "",
  api_key: "",
  collection_interval: 5,
  description: "",
  enabled: true,
};

export function GPUMonitorDashboard({ domain }: { domain?: PerfDomain }) {
  const params = useParams();
  const projectId = params.projectId as string;

  const [configs, setConfigs] = React.useState<MonitorConfig[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [status, setStatus] = React.useState<MonitorStatus | null>(null);
  const [report, setReport] = React.useState<MonitorReport | null>(null);
  const [selectedRunId, setSelectedRunId] = React.useState<string>("");

  // 配置对话框
  const [configDialogOpen, setConfigDialogOpen] = React.useState(false);
  const [editingConfig, setEditingConfig] = React.useState<MonitorConfig | null>(null);
  const [configForm, setConfigForm] = React.useState(EMPTY_CONFIG_FORM);
  const [saving, setSaving] = React.useState(false);
  const [deleteTarget, setDeleteTarget] = React.useState<MonitorConfig | null>(null);
  const [deleteBusy, setDeleteBusy] = React.useState(false);

  // 自动刷新
  const [autoRefresh, setAutoRefresh] = React.useState(false);
  const refreshIntervalRef = React.useRef<NodeJS.Timeout | null>(null);

  const loadConfigs = React.useCallback(async () => {
    setLoading(true);
    try {
      const res = await listMonitorConfigs(projectId, domain);
      setConfigs(res.items);
    } catch (e) {
      toast.error("加载监控配置失败: " + (e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [projectId, domain]);

  const loadStatus = React.useCallback(async () => {
    try {
      const res = await getMonitoringStatus(projectId, domain);
      setStatus(res);
    } catch (e) {
      console.error("加载监控状态失败:", e);
    }
  }, [projectId, domain]);

  const loadReport = React.useCallback(async () => {
    if (!selectedRunId) return;
    try {
      const res = await getMonitorReport(projectId, selectedRunId, domain);
      setReport(res);
    } catch (e) {
      toast.error("加载监控报告失败: " + (e as Error).message);
    }
  }, [projectId, selectedRunId, domain]);

  React.useEffect(() => {
    loadConfigs();
    loadStatus();
  }, [loadConfigs, loadStatus]);

  React.useEffect(() => {
    if (selectedRunId) {
      loadReport();
    }
  }, [selectedRunId, loadReport]);

  // 自动刷新控制
  React.useEffect(() => {
    if (autoRefresh) {
      refreshIntervalRef.current = setInterval(() => {
        loadStatus();
        if (selectedRunId) {
          loadReport();
        }
      }, 5000);
    } else {
      if (refreshIntervalRef.current) {
        clearInterval(refreshIntervalRef.current);
        refreshIntervalRef.current = null;
      }
    }

    return () => {
      if (refreshIntervalRef.current) {
        clearInterval(refreshIntervalRef.current);
      }
    };
  }, [autoRefresh, loadStatus, loadReport, selectedRunId]);

  const handleStartMonitoring = async (configId: string) => {
    try {
      await startMonitoring(projectId, configId);
      toast.success("监控已启动");
      loadStatus();
    } catch (e) {
      toast.error("启动监控失败: " + (e as Error).message);
    }
  };

  const handleStopMonitoring = async () => {
    try {
      const res = await stopMonitoring(projectId);
      toast.success(`监控已停止，共采集 ${res.snapshots_collected || 0} 个快照`);
      loadStatus();
    } catch (e) {
      toast.error("停止监控失败: " + (e as Error).message);
    }
  };

  const openNewConfig = () => {
    setEditingConfig(null);
    setConfigForm(EMPTY_CONFIG_FORM);
    setConfigDialogOpen(true);
  };

  const openEditConfig = (config: MonitorConfig) => {
    setEditingConfig(config);
    setConfigForm({
      name: config.name || "",
      api_base_url: config.api_base_url,
      api_key: "", // 不回填密钥
      collection_interval: config.collection_interval,
      description: config.description || "",
      enabled: config.enabled,
    });
    setConfigDialogOpen(true);
  };

  const saveConfig = async () => {
    if (!configForm.api_base_url) {
      toast.error("请填写 API 地址");
      return;
    }

    setSaving(true);
    try {
      if (editingConfig) {
        await updateMonitorConfig(projectId, editingConfig.id, configForm);
        toast.success("配置已更新");
      } else {
        await createMonitorConfig(projectId, {...configForm, category: domain});
        toast.success("配置已创建");
      }
      setConfigDialogOpen(false);
      loadConfigs();
    } catch (e) {
      toast.error("保存配置失败: " + (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const handleConfirmDeleteConfig = async () => {
    if (!deleteTarget) return;
    setDeleteBusy(true);
    try {
      await deleteMonitorConfig(projectId, deleteTarget.id);
      toast.success("配置已删除");
      setDeleteTarget(null);
      loadConfigs();
    } catch (e) {
      toast.error("删除配置失败: " + (e as Error).message);
    } finally {
      setDeleteBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* 页面标题 */}
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <Activity className="h-6 w-6 text-blue-500" />
            {domain ? `${PERF_DOMAINS[domain].title} · ` : ""}GPU 性能监控大屏
          </h2>
          <p className="text-sm text-muted-foreground mt-1">
            实时监控 GPU 资源利用率和模型推理性能
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex items-center gap-2">
            <Switch checked={autoRefresh} onCheckedChange={setAutoRefresh} />
            <Label className="text-sm">自动刷新</Label>
          </div>
          <Button variant="outline" size="sm" onClick={() => { loadStatus(); if (selectedRunId) loadReport(); }}>
            <RefreshCw className="h-4 w-4" />
          </Button>
          <Button onClick={openNewConfig}>
            <Plus className="mr-1.5 h-4 w-4" />
            新建配置
          </Button>
        </div>
      </div>

      {/* 顶部：双 Tab 切换（原有 GPUstack 自研监控 vs 新增 Grafana 全量大屏） */}
      <Tabs defaultValue="grafana" className="space-y-4">
        <TabsList>
          <TabsTrigger value="gpustack" className="flex items-center gap-2">
            <Activity className="h-3.5 w-3.5" />
            GPUstack 原生监控
          </TabsTrigger>
          <TabsTrigger value="grafana" className="flex items-center gap-2">
            <LayoutGrid className="h-3.5 w-3.5" />
            Grafana 大屏
          </TabsTrigger>
        </TabsList>

        {/* ============ Grafana Tab ============ */}
        <TabsContent value="grafana" className="space-y-4 m-0">
          <GrafanaPanel projectId={projectId} />
        </TabsContent>

        {/* ============ GPUstack Tab(原有自研大屏) ============ */}
        <TabsContent value="gpustack" className="space-y-6 m-0">

      {/* 监控状态卡片 */}
      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">监控状态</CardTitle>
            <Activity className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {status?.status === "running" ? "运行中" : "未启动"}
            </div>
            <p className="text-xs text-muted-foreground">
              {status?.status === "running"
                ? `已采集 ${status.snapshots_count || 0} 个快照`
                : "点击配置卡片的启动按钮开始监控"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">采集间隔</CardTitle>
            <Zap className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{status?.collection_interval || 5}s</div>
            <p className="text-xs text-muted-foreground">
              {status?.latest_snapshot_time
                ? `最新快照: ${new Date(status.latest_snapshot_time * 1000).toLocaleTimeString()}`
                : "暂无数据"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">配置数量</CardTitle>
            <Settings className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{configs.length}</div>
            <p className="text-xs text-muted-foreground">
              {configs.filter((c) => c.enabled).length} 个已启用
            </p>
          </CardContent>
        </Card>
      </div>

      {/* 监控配置列表 */}
      <Card>
        <CardHeader>
          <CardTitle>监控配置</CardTitle>
          <CardDescription>管理 GPUstack API 连接配置</CardDescription>
        </CardHeader>
        <CardContent>
          {loading ? (
            <div className="flex items-center justify-center py-8">
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            </div>
          ) : configs.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">
              <Settings className="h-12 w-12 mx-auto mb-3 opacity-50" />
              <p>暂无监控配置</p>
              <p className="text-sm mt-1">点击"新建配置"添加 GPUstack API 连接</p>
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>名称</TableHead>
                  <TableHead>API 地址</TableHead>
                  <TableHead>采集间隔</TableHead>
                  <TableHead>状态</TableHead>
                  <TableHead className="text-right">操作</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {configs.map((config) => (
                  <TableRow key={config.id}>
                    <TableCell className="font-medium">{config.name || "-"}</TableCell>
                    <TableCell className="font-mono text-xs">{config.api_base_url}</TableCell>
                    <TableCell>{config.collection_interval}s</TableCell>
                    <TableCell>
                      <Badge variant={config.enabled ? "default" : "secondary"}>
                        {config.enabled ? "已启用" : "已禁用"}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-right space-x-2">
                      {config.enabled && (
                        <>
                          {status?.status !== "running" ? (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => handleStartMonitoring(config.id)}
                            >
                              <Play className="h-3.5 w-3.5" />
                            </Button>
                          ) : (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={handleStopMonitoring}
                            >
                              <Square className="h-3.5 w-3.5" />
                            </Button>
                          )}
                        </>
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => openEditConfig(config)}
                      >
                        <Settings className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setDeleteTarget(config)}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {/* 监控报告 */}
      {selectedRunId && report && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <BarChart3 className="h-5 w-5" />
              监控报告
            </CardTitle>
            <CardDescription>
              采集时段: {new Date(report.collection_period.start_time * 1000).toLocaleString()} -{" "}
              {new Date(report.collection_period.end_time * 1000).toLocaleString()}
              {" "}({report.collection_period.duration_seconds.toFixed(0)}s, {report.collection_period.total_snapshots} 个快照)
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-6">
            {/* GPU 统计 */}
            <div>
              <h3 className="text-lg font-semibold mb-3 flex items-center gap-2">
                <Cpu className="h-5 w-5" />
                GPU 资源统计
              </h3>
              <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
                {Object.entries(report.gpu_statistics).map(([gpuId, stats]) => (
                  <Card key={gpuId}>
                    <CardHeader className="pb-2">
                      <CardTitle className="text-sm">{gpuId}</CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-2">
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-muted-foreground">利用率</span>
                        <span className="text-sm font-medium">
                          {(stats as any).utilization_avg.toFixed(1)}% / {(stats as any).utilization_max.toFixed(1)}%
                        </span>
                      </div>
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-muted-foreground">显存</span>
                        <span className="text-sm font-medium">
                          {(stats as any).memory_utilization_avg.toFixed(1)}% / {(stats as any).memory_utilization_max.toFixed(1)}%
                        </span>
                      </div>
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-muted-foreground">温度</span>
                        <span className="text-sm font-medium">
                          {(stats as any).temperature_avg.toFixed(1)}°C / {(stats as any).temperature_max.toFixed(1)}°C
                        </span>
                      </div>
                    </CardContent>
                  </Card>
                ))}
              </div>
            </div>

            {/* 模型统计 */}
            <div>
              <h3 className="text-lg font-semibold mb-3 flex items-center gap-2">
                <TrendingUp className="h-5 w-5" />
                模型推理统计
              </h3>
              <div className="grid gap-4 md:grid-cols-2">
                {Object.entries(report.model_statistics).map(([modelName, stats]) => (
                  <Card key={modelName}>
                    <CardHeader className="pb-2">
                      <CardTitle className="text-sm">{modelName}</CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-2">
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-muted-foreground">请求速率</span>
                        <span className="text-sm font-medium">
                          {(stats as any).requests_per_minute_avg.toFixed(1)} / {(stats as any).requests_per_minute_max.toFixed(1)} RPM
                        </span>
                      </div>
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-muted-foreground">Token 生成</span>
                        <span className="text-sm font-medium">
                          {(stats as any).token_generation_rate_avg.toFixed(1)} tokens/s
                        </span>
                      </div>
                      {(stats as any).ttft_p95_avg && (
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-muted-foreground">TTFT P95</span>
                          <span className="text-sm font-medium">
                            {(stats as any).ttft_p95_avg.toFixed(1)} ms
                          </span>
                        </div>
                      )}
                      {(stats as any).tpot_avg && (
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-muted-foreground">TPOT</span>
                          <span className="text-sm font-medium">
                            {(stats as any).tpot_avg.toFixed(1)} ms
                          </span>
                        </div>
                      )}
                    </CardContent>
                  </Card>
                ))}
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* 配置对话框 */}
      <Dialog open={configDialogOpen} onOpenChange={setConfigDialogOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{editingConfig ? "编辑配置" : "新建配置"}</DialogTitle>
            <DialogDescription>
              配置 GPUstack API 连接信息
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            <div className="space-y-2">
              <Label>配置名称</Label>
              <Input
                value={configForm.name}
                onChange={(e) => setConfigForm({ ...configForm, name: e.target.value })}
                placeholder="如: B300 集群监控"
              />
            </div>

            <div className="space-y-2">
              <Label>API 地址 *</Label>
              <Input
                value={configForm.api_base_url}
                onChange={(e) => setConfigForm({ ...configForm, api_base_url: e.target.value })}
                placeholder="http://10.200.84.104:50090"
              />
            </div>

            <div className="space-y-2">
              <Label>API 密钥 / 凭证</Label>
              <Input
                type="password"
                value={configForm.api_key}
                onChange={(e) => setConfigForm({ ...configForm, api_key: e.target.value })}
                placeholder={editingConfig ? "(留空不修改)" : "用户名:密码 或 Bearer Token"}
              />
              <p className="text-xs text-muted-foreground">
                GPUStack 用户登录:填 <code>用户名:密码</code>(如 <code>dev:xxxx</code>);API Key:直接粘贴 Token
              </p>
            </div>

            <div className="space-y-2">
              <Label>采集间隔（秒）</Label>
              <Select
                value={String(configForm.collection_interval)}
                onValueChange={(v) => setConfigForm({ ...configForm, collection_interval: parseInt(v) })}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="1">1 秒</SelectItem>
                  <SelectItem value="5">5 秒</SelectItem>
                  <SelectItem value="10">10 秒</SelectItem>
                  <SelectItem value="30">30 秒</SelectItem>
                  <SelectItem value="60">60 秒</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-2">
              <Label>说明</Label>
              <Input
                value={configForm.description}
                onChange={(e) => setConfigForm({ ...configForm, description: e.target.value })}
                placeholder="可选描述"
              />
            </div>

            <div className="flex items-center space-x-2">
              <Switch
                id="enabled"
                checked={configForm.enabled}
                onCheckedChange={(v) => setConfigForm({ ...configForm, enabled: v })}
              />
              <Label htmlFor="enabled">启用此配置</Label>
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setConfigDialogOpen(false)} disabled={saving}>
              取消
            </Button>
            <Button onClick={saveConfig} disabled={saving}>
              {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              {editingConfig ? "保存" : "创建"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
        </TabsContent>
      </Tabs>

      <ConfirmDeleteDialog
        open={!!deleteTarget}
        onOpenChange={(v) => { if (!v) setDeleteTarget(null); }}
        title="删除监控配置"
        description={deleteTarget ? `确定删除配置「${deleteTarget.name || deleteTarget.api_base_url}」?该操作不可撤销。` : undefined}
        targetLabel={deleteTarget?.name || deleteTarget?.api_base_url}
        onConfirm={handleConfirmDeleteConfig}
        busy={deleteBusy}
      />
    </div>
  );
}

export default function PerfMonitorPage() {
  return <GPUMonitorDashboard />;
}

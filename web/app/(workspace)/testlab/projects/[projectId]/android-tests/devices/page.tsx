"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  RefreshCw,
  Smartphone,
  Usb,
  AlertTriangle,
  CheckCircle2,
  XCircle,
  Loader2,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import {
  listAndroidDevices,
  type AndroidDeviceInfo,
} from "@/features/testlab/legacy/lib/api/android-devices";

/* 设备状态徽标 */
function StateBadge({ state }: { state: string }) {
  if (state === "device") {
    return (
      <Badge className="border-green-500 bg-green-50 text-green-700 dark:bg-green-950/30">
        <CheckCircle2 className="mr-1 h-3 w-3" />
        在线
      </Badge>
    );
  }
  if (state === "unauthorized") {
    return (
      <Badge variant="outline" className="border-amber-500 text-amber-700">
        <AlertTriangle className="mr-1 h-3 w-3" />
        未授权
      </Badge>
    );
  }
  if (state === "offline") {
    return (
      <Badge variant="outline" className="border-gray-400 text-gray-600">
        <XCircle className="mr-1 h-3 w-3" />
        离线
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className="border-gray-400 text-gray-500">
      {state}
    </Badge>
  );
}

export default function AndroidDevicesPage() {
  const params = useParams();
  const _projectId = params.projectId as string;
  const [loading, setLoading] = React.useState(false);
  const [available, setAvailable] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [devices, setDevices] = React.useState<AndroidDeviceInfo[]>([]);
  const [lastRefreshAt, setLastRefreshAt] = React.useState<Date | null>(null);

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      const payload = await listAndroidDevices();
      setAvailable(payload.available);
      setError(payload.error);
      setDevices(payload.devices);
      setLastRefreshAt(new Date());
    } catch (e) {
      setAvailable(false);
      setError(e instanceof Error ? e.message : String(e));
      setDevices([]);
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const online = devices.filter((d) => d.state === "device");
  const unauthorized = devices.filter((d) => d.state === "unauthorized");
  const offline = devices.filter((d) => d.state === "offline");

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold">Android 设备列表</h2>
          <p className="text-sm text-muted-foreground">
            通过本机 <code className="rounded bg-muted px-1 py-0.5 text-xs">adb devices -l</code> 实时扫描,5 秒自动刷新
          </p>
        </div>
        <div className="flex items-center gap-2">
          {lastRefreshAt && (
            <span className="text-xs text-muted-foreground">
              最近刷新 {lastRefreshAt.toLocaleTimeString()}
            </span>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={() => void refresh()}
            disabled={loading}
          >
            {loading ? (
              <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            )}
            刷新
          </Button>
        </div>
      </div>

      {/* adb 不可用横幅 */}
      {!available && (
        <div className="rounded-lg border border-red-300 bg-red-50 p-4 dark:border-red-800 dark:bg-red-950/30">
          <div className="flex items-start gap-3">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-600" />
            <div className="flex-1 text-sm">
              <div className="font-medium text-red-800 dark:text-red-200">
                ADB 环境不可用
              </div>
              <div className="mt-1 text-red-700 dark:text-red-300">
                {error || "未检测到 adb 命令"}
              </div>
              <div className="mt-2 space-y-1 text-xs text-red-600/90 dark:text-red-400">
                <div>· 安装 Android SDK Platform Tools</div>
                <div>
                  · 下载:{" "}
                  <code className="rounded bg-red-100 px-1 dark:bg-red-900/40">
                    https://developer.android.com/tools/releases/platform-tools
                  </code>
                </div>
                <div>· 解压后把 <code>platform-tools</code> 目录加入系统 PATH,然后重启本服务</div>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 概览统计 */}
      <div className="testlab-stats-grid">
        <div className="rounded-lg border bg-card p-3">
          <div className="text-xs text-muted-foreground">总设备</div>
          <div className="mt-1 text-xl font-semibold">{devices.length}</div>
        </div>
        <div className="rounded-lg border border-green-200 bg-card p-3 dark:border-green-900">
          <div className="text-xs text-muted-foreground">在线可用</div>
          <div className="mt-1 text-xl font-semibold text-green-700">{online.length}</div>
        </div>
        <div className="rounded-lg border border-amber-200 bg-card p-3 dark:border-amber-900">
          <div className="text-xs text-muted-foreground">未授权</div>
          <div className="mt-1 text-xl font-semibold text-amber-700">
            {unauthorized.length}
          </div>
        </div>
        <div className="rounded-lg border border-gray-200 bg-card p-3 dark:border-gray-700">
          <div className="text-xs text-muted-foreground">离线</div>
          <div className="mt-1 text-xl font-semibold text-gray-600">{offline.length}</div>
        </div>
      </div>

      {/* 设备表格 */}
      <div className="min-w-0 overflow-x-auto rounded-lg border bg-card">
        <table className="w-full min-w-[760px] text-sm">
          <thead className="bg-muted/40 text-xs">
            <tr>
              <th className="px-4 py-2.5 text-left font-medium text-muted-foreground">
                序列号
              </th>
              <th className="px-4 py-2.5 text-left font-medium text-muted-foreground">
                状态
              </th>
              <th className="px-4 py-2.5 text-left font-medium text-muted-foreground">
                型号
              </th>
              <th className="px-4 py-2.5 text-left font-medium text-muted-foreground">
                Product
              </th>
              <th className="px-4 py-2.5 text-left font-medium text-muted-foreground">
                USB
              </th>
              <th className="px-4 py-2.5 text-left font-medium text-muted-foreground">
                Transport
              </th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {devices.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-12 text-center text-muted-foreground">
                  {available ? (
                    <div className="flex flex-col items-center gap-2">
                      <Smartphone className="h-8 w-8 text-muted-foreground/50" />
                      <div>未检测到设备</div>
                      <div className="max-w-md text-xs">
                        请确认手机已开启「开发者选项 → USB 调试」并用数据线连接;
                        首次连接手机端会弹出「允许 USB 调试授权」需手动确认。
                      </div>
                    </div>
                  ) : (
                    <div className="text-xs">ADB 不可用,请先配置环境</div>
                  )}
                </td>
              </tr>
            ) : (
              devices.map((device) => (
                <tr key={device.serial} className="hover:bg-muted/30">
                  <td className="px-4 py-2.5 font-mono text-xs">{device.serial}</td>
                  <td className="px-4 py-2.5">
                    <StateBadge state={device.state} />
                  </td>
                  <td className="px-4 py-2.5">{device.model || "—"}</td>
                  <td className="px-4 py-2.5 text-muted-foreground">
                    {device.product || "—"}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-xs text-muted-foreground">
                    {device.usb || "—"}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-xs text-muted-foreground">
                    {device.transport_id || "—"}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* 使用要点 */}
      <div className="rounded-lg border bg-muted/30 p-4 text-xs leading-relaxed text-muted-foreground">
        <div className="mb-2 flex items-center gap-1.5 font-medium text-foreground">
          <Usb className="h-3.5 w-3.5" />
          设备接入要点
        </div>
        <ul className="list-inside list-disc space-y-1">
          <li>「未授权」代表手机端还未点击「允许 USB 调试」弹窗;拔出 USB 重插并勾选「一律允许」。</li>
          <li>「离线」可尝试执行 <code>adb kill-server && adb start-server</code>,或换数据线/换 USB 口。</li>
          <li>场景执行时建议把设备序列号写入场景的 <code>device_id</code>,避免多设备混淆。</li>
          <li>无线调试:手机连同一局域网后可 <code>adb connect &lt;ip&gt;:5555</code>,会显示为 <code>&lt;ip&gt;:5555</code> 序列号。</li>
        </ul>
      </div>
    </div>
  );
}

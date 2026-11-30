/**
 * API 场景列表组件
 *
 * 场景设计页中列:勾选归纳/铅笔行内改名/文件夹徽标/点击进入详情
 * 结构对齐 Web 侧 web-sub-function-list；仅完整直属文件夹开放原子拖动排序
 */
"use client";

import * as React from "react";
import { toast } from "sonner";
import {
  FileCode,
  CheckCircle2,
  Clock,
  Loader2,
  MoreVertical,
  Pencil,
  Play,
  FolderInput,
  Folder,
  Sparkles,
  Trash2,
} from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import type { APIScenario } from "@/features/testlab/legacy/lib/api/api-scenarios";
import { apiScenarioApi } from "@/features/testlab/legacy/lib/api/api-scenarios";
import {
  ScenarioDndContext,
  ScenarioDragHandle,
  ScenarioSortStatus,
  useScenarioSorting,
  useSortableScenarioItem,
} from "@/features/testlab/legacy/components/scenario-sort/scenario-dnd";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import {
  RadioGroup,
  RadioGroupItem,
} from "@/features/testlab/legacy/components/ui/radio-group";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";

const PRIORITY_COLORS: Record<string, string> = {
  P0: "bg-red-500 text-white",
  P1: "bg-orange-500 text-white",
  P2: "bg-blue-500 text-white",
  P3: "bg-gray-400 text-white",
};

/** 场景列表分页大小(2026-11-10 用户定:滚改翻页,12 条/页) */
const PAGE_SIZE = 12;

type ScenarioRowProps = Omit<APIScenarioListProps, "scenarios" | "loading"> & {
  scenario: APIScenario;
  checkedIds: Set<string>;
  generating: boolean;
  sortingEnabled: boolean;
  onToggleChecked: (id: string, checked: boolean) => void;
  onOpenGenDialog: (scenario: APIScenario) => void;
};

/** 模块级稳定行组件：局部拖动不会重建详情和编辑状态。 */
function ScenarioRow({
  scenario,
  selectedId,
  checkedIds,
  generating,
  sortingEnabled,
  onToggleChecked,
  onOpenGenDialog,
  onSelectScenario,
  onRenameScenario,
  onMoveScenario,
  onDeleteScenario,
  onViewScenario,
  onViewScenarioCases,
  onRunScenario,
  onInlineRename,
  folderNames,
  renderExpanded,
  projectId,
}: ScenarioRowProps) {
  const [editing, setEditing] = React.useState(false);
  const [editValue, setEditValue] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const sortable = useSortableScenarioItem(scenario.id, !sortingEnabled);

  const beginEdit = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!onInlineRename) return;
    setEditValue(scenario.name || "");
    setEditing(true);
  };
  const cancelEdit = () => {
    setEditing(false);
    setEditValue("");
  };
  const saveEdit = async () => {
    const value = editValue.trim();
    if (!value || value === scenario.name || !onInlineRename) {
      cancelEdit();
      return;
    }
    try {
      setSaving(true);
      await onInlineRename(scenario.id, value);
      setEditing(false);
      setEditValue("");
    } catch {
      // toast 由上层处理，保持编辑态供重试。
    } finally {
      setSaving(false);
    }
  };
  const noScript = scenario.total_cases > 0 && scenario.with_script_count === 0;

  return (
    <div
      ref={sortable.setNodeRef}
      style={sortable.style}
      className={cn(
        "group border-b hover:bg-muted/50 transition-colors cursor-pointer",
        selectedId === scenario.id && "bg-muted/30",
      )}
      onClick={() => onSelectScenario(scenario.id === selectedId ? "" : scenario.id)}
    >
      <div className="flex items-center gap-2 2xl:gap-3 p-2.5 2xl:p-3">
        <Checkbox
          checked={checkedIds.has(scenario.id)}
          onCheckedChange={(checked) => onToggleChecked(scenario.id, checked === true)}
          onClick={(e) => e.stopPropagation()}
          aria-label={`选择 ${scenario.name}`}
        />
        <ScenarioDragHandle
          name={scenario.name}
          disabled={!sortingEnabled}
          attributes={sortable.attributes}
          listeners={sortable.listeners}
        />
        <div className="flex-shrink-0">
          {scenario.total_cases > 0 && !noScript ? (
            <CheckCircle2 className="h-4 w-4 2xl:h-5 2xl:w-5 text-green-500" />
          ) : (
            <Clock className="h-4 w-4 2xl:h-5 2xl:w-5 text-muted-foreground" />
          )}
        </div>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-1.5 2xl:gap-2 mb-0.5 2xl:mb-1">
            {editing ? (
              <Input
                value={editValue}
                disabled={saving}
                autoFocus
                onChange={(e) => setEditValue(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void saveEdit();
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    cancelEdit();
                  }
                }}
                onBlur={() => { if (!saving) void saveEdit(); }}
                onClick={(e) => e.stopPropagation()}
                onDoubleClick={(e) => e.stopPropagation()}
                className="h-7 text-sm font-medium max-w-[260px]"
              />
            ) : (
              <>
                <h4 className="text-[13px] 2xl:text-sm font-medium truncate">{scenario.name}</h4>
                {onInlineRename && (
                  <button
                    type="button"
                    onClick={beginEdit}
                    aria-label={`编辑 ${scenario.name} 名称`}
                    className="h-5 w-5 2xl:h-6 2xl:w-6 inline-flex items-center justify-center rounded-md text-muted-foreground opacity-40 hover:opacity-100 hover:bg-accent hover:text-foreground transition-opacity shrink-0"
                  >
                    <Pencil className="h-3 w-3 2xl:h-3.5 2xl:w-3.5" />
                  </button>
                )}
              </>
            )}
            {scenario.priorities.map((priority) => (
              <Badge key={priority} className={cn("text-[11px] 2xl:text-xs", PRIORITY_COLORS[priority] ?? "bg-gray-500 text-white")}>
                {priority}
              </Badge>
            ))}
          </div>
          <div className="flex items-center gap-2 2xl:gap-3 text-[11px] 2xl:text-xs text-muted-foreground">
            {noScript && <><span className="text-yellow-600">用例脚本待生成</span><span>•</span></>}
            {scenario.latest_case_at && <span>最近用例 {new Date(scenario.latest_case_at).toLocaleString()}</span>}
            {scenario.folder_id && folderNames?.[scenario.folder_id] && (
              <>
                <span>•</span>
                <Badge variant="outline" className="text-[11px] 2xl:text-xs font-normal shrink-0">
                  <Folder className="mr-1 h-3 w-3" />
                  {folderNames[scenario.folder_id]}
                </Badge>
              </>
            )}
          </div>
        </div>
        <div className="flex-shrink-0 text-right">
          <div className="flex items-center gap-1 text-[13px] 2xl:text-sm">
            <FileCode className="h-3 w-3 text-muted-foreground" />
            <span>{scenario.total_cases}</span>
          </div>
          <div className="text-[11px] 2xl:text-xs text-muted-foreground">测试用例</div>
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild onClick={(e) => e.stopPropagation()}>
            <Button
              variant="ghost"
              size="icon"
              className="h-6 w-6 2xl:h-7 2xl:w-7 shrink-0 opacity-100 md:opacity-60 md:group-hover:opacity-100"
            >
              <MoreVertical className="h-3.5 w-3.5 2xl:h-4 2xl:w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onRenameScenario?.(scenario); }}>
              <Pencil className="mr-2 h-4 w-4" />重命名
            </DropdownMenuItem>
            <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onMoveScenario?.(scenario); }}>
              <FolderInput className="mr-2 h-4 w-4" />移动到文件夹
            </DropdownMenuItem>
            {onDeleteScenario && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem className="text-red-600 focus:text-red-600" onClick={(e) => { e.stopPropagation(); onDeleteScenario(scenario); }}>
                  <Trash2 className="mr-2 h-4 w-4" />删除场景
                </DropdownMenuItem>
              </>
            )}
            <DropdownMenuSeparator />
            {projectId && (
              <DropdownMenuItem disabled={generating} onClick={(e) => { e.stopPropagation(); onOpenGenDialog(scenario); }}>
                <Sparkles className="mr-2 h-4 w-4 text-purple-500" />AI 生成测试
              </DropdownMenuItem>
            )}
            {onViewScenario && (
              <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onViewScenario(scenario); }}>
                <CheckCircle2 className="mr-2 h-4 w-4" />查看详情
              </DropdownMenuItem>
            )}
            {onViewScenarioCases && (
              <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onViewScenarioCases(scenario); }}>
                <FileCode className="mr-2 h-4 w-4" />查看测试用例
              </DropdownMenuItem>
            )}
            {onRunScenario && (
              <DropdownMenuItem onClick={(e) => { e.stopPropagation(); onRunScenario(scenario); }}>
                <Play className="mr-2 h-4 w-4" />运行测试
              </DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {renderExpanded && selectedId === scenario.id && (
        <div className="border-t bg-muted/10 px-3 py-3" onClick={(e) => e.stopPropagation()}>
          {renderExpanded(scenario)}
        </div>
      )}
    </div>
  );
}

interface APIScenarioListProps {
  scenarios: APIScenario[];
  loading: boolean;
  selectedId?: string | null;
  onSelectScenario: (scenarioId: string) => void;
  onRenameScenario?: (scenario: APIScenario) => void;
  onMoveScenario?: (scenario: APIScenario) => void;
  onDeleteScenario?: (scenario: APIScenario) => void;
  onBatchMoveScenarios?: (scenarios: APIScenario[]) => void;
  /** 批量执行勾选场景下所有用例 */
  onBatchRunScenarios?: (scenarios: APIScenario[]) => void;
  /** 项目标识符(PR-1 之类),用于「AI 生成测试」调 generate-tests API;必传 */
  projectId?: string;
  /** AI 生成任务创建成功后的回调(页面可刷新/提示) */
  onAIGenerated?: (taskId: string, strategy: string) => void;
  /** 三点菜单:打开场景详情 */
  onViewScenario?: (scenario: APIScenario) => void;
  /** 三点菜单:定位到该场景的测试用例 */
  onViewScenarioCases?: (scenario: APIScenario) => void;
  /** 三点菜单:运行该场景(单场景批量执行) */
  onRunScenario?: (scenario: APIScenario) => void;
  onInlineRename?: (scenarioId: string, newName: string) => Promise<void> | void;
  /** 文件夹 id -> 展示名称(用于场景行副标题徽标) */
  folderNames?: Record<string, string>;
  showHeader?: boolean;
  /** 选中场景行内展开的额外内容(与 web-sub-function-list 手风琴同款交互) */
  renderExpanded?: (scenario: APIScenario) => React.ReactNode;
  /** 一次保存完整直属文件夹；空数组只表示失败后的重新读取。 */
  onReorderScenarios?: (orderedIds: string[]) => Promise<APIScenario[] | undefined>;
}

export function APIScenarioList({
  scenarios,
  loading,
  selectedId,
  onSelectScenario,
  onRenameScenario,
  onMoveScenario,
  onDeleteScenario,
  onBatchMoveScenarios,
  onBatchRunScenarios,
  projectId,
  onAIGenerated,
  onViewScenario,
  onViewScenarioCases,
  onRunScenario,
  onInlineRename,
  folderNames,
  showHeader = true,
  renderExpanded,
  onReorderScenarios,
}: APIScenarioListProps) {
  const [checkedIds, setCheckedIds] = React.useState<Set<string>>(new Set());
  // 客户端分页(2026-11-10 用户定:滚改翻页):新数据到达或换文件夹,重置回第 1 页
  const [currentPage, setCurrentPage] = React.useState(1);
  React.useEffect(() => {
    setCurrentPage(1);
  }, [scenarios]);
  const totalPages = Math.max(1, Math.ceil((scenarios?.length || 0) / PAGE_SIZE));
  const safePage = Math.min(currentPage, totalPages);
  const pageStart = (safePage - 1) * PAGE_SIZE;
  // 分页仅用于显示；排序保存仍由完整数组计算。
  // 「AI 生成测试」对话框(任务式,对齐 web-sub-function)
  const [genDialogOpen, setGenDialogOpen] = React.useState(false);
  const [genTarget, setGenTarget] = React.useState<APIScenario | null>(null);
  const [genStrategy, setGenStrategy] = React.useState<"existing" | "merge" | "new">("existing");
  const [genNotes, setGenNotes] = React.useState("");
  const [generating, setGenerating] = React.useState(false);

  const handleOpenGenDialog = (scenario: APIScenario) => {
    setGenTarget(scenario);
    setGenStrategy("existing");
    setGenNotes("");
    setGenDialogOpen(true);
  };

  const handleSubmitGen = async () => {
    if (!genTarget) return;
    if (!projectId) {
      toast.error("缺少 projectId,无法触发 AI 生成");
      return;
    }
    if (generating) return;
    const tid = toast.loading(`正在为「${genTarget.name}」创建 AI 生成任务...`);
    setGenerating(true);
    try {
      const resp = await apiScenarioApi.generateTests(projectId, genTarget.id, {
        strategy: genStrategy,
        notes: genNotes.trim() || undefined,
      });
      toast.success(
        `任务已提交 (task_id=${resp.task_id})。请到「用例设计」查看实时进度`,
        { id: tid, duration: 4000 }
      );
      setGenDialogOpen(false);
      setGenTarget(null);
      setGenNotes("");
      onAIGenerated?.(resp.task_id, resp.strategy);
    } catch (err: any) {
      toast.error(`AI 生成失败: ${err?.message || err}`, { id: tid, duration: 5000 });
    } finally {
      setGenerating(false);
    }
  };

  // 列表变化后清掉已不存在的勾选项
  React.useEffect(() => {
    setCheckedIds((prev) => {
      const live = new Set((scenarios || []).map((s) => s.id));
      const next = new Set([...prev].filter((id) => live.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [scenarios]);

  const toggleChecked = (id: string, checked: boolean) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const allChecked =
    scenarios.length > 0 && scenarios.every((s) => checkedIds.has(s.id));

  const toggleAll = (checked: boolean) => {
    setCheckedIds(checked ? new Set(scenarios.map((s) => s.id)) : new Set());
  };
  const sorting = useScenarioSorting({ scenarios, saveOrder: onReorderScenarios });
  const pagedScenarios = sorting.local.slice(pageStart, pageStart + PAGE_SIZE);
  sorting.visibleIdsRef.current = pagedScenarios.map((scene) => scene.id);

  return (
    <div className="flex h-full flex-col">
      {/* 顶部标题栏 — 2026-11-09 紧凑化对齐 web-tests */}
      {showHeader && (
        <div className="flex items-center justify-between border-b px-3 2xl:px-4 py-2 2xl:py-3 bg-muted/20">
          <div className="flex items-center gap-2 min-w-0">
            <FileCode className="h-4 w-4 2xl:h-5 2xl:w-5 text-blue-500 shrink-0" />
            <h2 className="text-sm 2xl:text-base font-semibold truncate">场景列表</h2>
            <span className="text-[11px] 2xl:text-xs text-muted-foreground">({scenarios.length})</span>
          </div>
        </div>
      )}

      {/* 批量工具条 */}
      {scenarios.length > 0 && (
        <div className="flex items-center gap-2 2xl:gap-3 border-b px-3 2xl:px-4 py-1.5 2xl:py-2 bg-muted/10">
          <Checkbox
            checked={allChecked}
            onCheckedChange={(checked) => toggleAll(checked === true)}
            aria-label="全选"
          />
          <span className="text-[13px] 2xl:text-sm text-muted-foreground">
            {checkedIds.size > 0 ? `已选 ${checkedIds.size} 项` : "全选"}
          </span>
          <div className="flex-1" />
          {checkedIds.size > 0 && (
            <>
              {onBatchRunScenarios && (
                <Button
                  variant="default"
                  size="sm"
                  onClick={() =>
                    onBatchRunScenarios(scenarios.filter((s) => checkedIds.has(s.id)))
                  }
                >
                  <Play className="mr-1 h-4 w-4" />
                  批量执行
                </Button>
              )}
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  onBatchMoveScenarios?.(scenarios.filter((s) => checkedIds.has(s.id)))
                }
              >
                <FolderInput className="mr-1 h-4 w-4" />
                归纳到文件夹
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setCheckedIds(new Set())}>
                清除选择
              </Button>
            </>
          )}
        </div>
      )}

      <ScenarioSortStatus saving={sorting.saving} enabled={sorting.sorting} disabledLabel="请进入文件夹后排序；不得在混合列表或当前分页中保存顺序" />

      {/* 列表 */}
      <ScrollArea className="flex-1">
        {loading ? (
          <div className="flex h-64 items-center justify-center">
            <div className="text-muted-foreground">加载中...</div>
          </div>
        ) : scenarios.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-4 py-16">
            <FileCode className="h-16 w-16 text-muted-foreground/30" />
            <div className="text-center">
              <h3 className="text-lg font-semibold mb-2">暂无场景</h3>
              <p className="text-sm text-muted-foreground">
                点击右上角「AI 智能生成」,按四阶段管线为接口批量生成场景与用例
              </p>
            </div>
          </div>
        ) : (
          <ScenarioDndContext {...sorting.dndProps} activeLabel={sorting.activeScenario?.name}>
            <SortableContext items={pagedScenarios.map((scene) => scene.id)} strategy={verticalListSortingStrategy}>
              {pagedScenarios.map((scenario) => (
                <ScenarioRow
                  key={scenario.id}
                  scenario={scenario}
                  selectedId={selectedId}
                  checkedIds={checkedIds}
                  generating={generating}
                  sortingEnabled={sorting.sorting && !sorting.saving}
                  onToggleChecked={toggleChecked}
                  onOpenGenDialog={handleOpenGenDialog}
                  onSelectScenario={onSelectScenario}
                  onRenameScenario={onRenameScenario}
                  onMoveScenario={onMoveScenario}
                  onDeleteScenario={onDeleteScenario}
                  onViewScenario={onViewScenario}
                  onViewScenarioCases={onViewScenarioCases}
                  onRunScenario={onRunScenario}
                  onInlineRename={onInlineRename}
                  folderNames={folderNames}
                  renderExpanded={renderExpanded}
                  projectId={projectId}
                />
              ))}
            </SortableContext>
          </ScenarioDndContext>
        )}
      </ScrollArea>

      {/* 翻页 */}
      {(scenarios?.length || 0) > PAGE_SIZE && (
        <div className="flex items-center justify-between border-t px-4 py-2 bg-muted/20">
          <div className="text-sm text-muted-foreground">
            显示 {pageStart + 1} - {Math.min(pageStart + PAGE_SIZE, scenarios.length)}, 共 {scenarios.length} 条
          </div>
          <div className="flex gap-1">
            <Button
              variant="outline"
              size="sm"
              onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
              disabled={safePage <= 1}
            >
              上一页
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
              disabled={safePage >= totalPages}
            >
              下一页
            </Button>
          </div>
        </div>
      )}

      {/* 「AI 生成测试」对话框(任务式,对齐 web-sub-function) */}
      <Dialog open={genDialogOpen} onOpenChange={setGenDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>AI 生成测试用例</DialogTitle>
            <DialogDescription>
              {genTarget ? `目标场景:「${genTarget.name}」` : "选择目标场景"}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <Label>生成策略</Label>
              <RadioGroup
                value={genStrategy}
                onValueChange={(v) => setGenStrategy(v as typeof genStrategy)}
              >
                <div className="flex items-center space-x-2">
                  <RadioGroupItem value="existing" id="gen-existing" />
                  <Label htmlFor="gen-existing" className="font-normal cursor-pointer">
                    补场景用例——继续扩当前场景 coverage
                  </Label>
                </div>
                <div className="flex items-center space-x-2">
                  <RadioGroupItem value="merge" id="gen-merge" />
                  <Label htmlFor="gen-merge" className="font-normal cursor-pointer">
                    场景合并场景——扩散到项目未覆盖接口,跨接口用例并入当前场景
                  </Label>
                </div>
                <div className="flex items-center space-x-2">
                  <RadioGroupItem value="new" id="gen-new" />
                  <Label htmlFor="gen-new" className="font-normal cursor-pointer">
                    新场景业务链路——用全项目接口产出 scope=scenario 的跨接口用例
                  </Label>
                </div>
              </RadioGroup>
            </div>
            <div className="space-y-2">
              <Label htmlFor="gen-notes">补充要求(可选)</Label>
              <Textarea
                id="gen-notes"
                value={genNotes}
                onChange={(e) => setGenNotes(e.target.value)}
                rows={3}
                placeholder="比如「重点覆盖鉴权失败分支」「参数化 5 组边界值」"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setGenDialogOpen(false)} disabled={generating}>
              取消
            </Button>
            <Button onClick={handleSubmitGen} disabled={generating || !projectId}>
              {generating ? (
                <>
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  提交中...
                </>
              ) : (
                "提交生成"
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

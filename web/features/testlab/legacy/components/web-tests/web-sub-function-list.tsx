/**
 * Web 子功能列表组件
 *
 * 显示 Web 功能下的子功能列表
 */
"use client";

import * as React from "react";
import {
  FileCode,
  CheckCircle2,
  Clock,
  AlertCircle,
  MoreVertical,
  ChevronLeft,
  ChevronRight,
  GripVertical,
  Pencil,
  FolderInput,
  Folder,
  Trash2,
  Sparkles,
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
import type { WebSubFunction } from "@/features/testlab/legacy/lib/api/web-functions";
import { generateTestsForSubFunction } from "@/features/testlab/legacy/lib/api/web-functions";
import { toast } from "sonner";
import {
  DndContext,
  DragOverlay,
  closestCenter,
  PointerSensor,
  KeyboardSensor,
  useSensor,
  useSensors,
  DragStartEvent,
  DragEndEvent,
} from "@dnd-kit/core";
import {
  useSortable,
  SortableContext,
  verticalListSortingStrategy,
  sortableKeyboardCoordinates,
  arrayMove,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";

interface WebSubFunctionListProps {
  /** 项目标识符 (PR-1 之类),用于调 generate-tests API;不传则禁用 AI 生成按钮 */
  projectIdentifier?: string;
  subFunctions: WebSubFunction[];
  loading: boolean;
  selectedId?: string | null;
  onSelectSubFunction: (subFunctionId: string) => void;
  onRenameSubFunction?: (subFunction: WebSubFunction) => void;
  onMoveSubFunction?: (subFunction: WebSubFunction) => void;
  onDeleteSubFunction?: (subFunction: WebSubFunction) => void;
  onBatchMoveSubFunctions?: (subFunctions: WebSubFunction[]) => void;
  onInlineRename?: (subFunctionId: string, newDisplayName: string) => Promise<void> | void;
  /** 文件夹 id -> 展示名称(用于场景行副标题徽标) */
  webFolderNames?: Record<string, string>;
  /** AI 生成完成后回调,父组件应刷新列表/详情 */
  onGeneratedTests?: (subFunctionId: string) => void;
  /** 手风琴行内展开:返回挂在选中行下方的详情内容;不传则无展开能力 */
  renderExpanded?: (subFunction: WebSubFunction) => React.ReactNode;
  pagination?: {
    page: number;
    pageSize: number;
    total: number;
    onPageChange: (page: number) => void;
  };
  /** 显式交互生成模式；其他组件不传时保持无人值守默认无头。 */
  webExecutionMode?: "headful" | "headless";
  /** 仅传入完整的同组场景时启用持久化拖动，避免分页造成排序冲突。 */
  onReorderSubFunctions?: (orderedIds: string[]) => Promise<void>;
  sortingDisabled?: boolean;
  sortingLabel?: string;
}

function getPriorityColor(priority: string): string {
  switch (priority) {
    case "critical":
      return "bg-red-500 text-white";
    case "high":
      return "bg-orange-500 text-white";
    case "medium":
      return "bg-yellow-500 text-white";
    case "low":
      return "bg-gray-500 text-white";
    default:
      return "bg-gray-500 text-white";
  }
}

function getTestTypeColor(testType: string): string {
  switch (testType) {
    case "functional":
      return "bg-blue-500 text-white";
    case "validation":
      return "bg-green-500 text-white";
    case "ui":
      return "bg-purple-500 text-white";
    default:
      return "bg-gray-500 text-white";
  }
}

interface DraggableSubFunctionRowProps {
  subFunction: WebSubFunction;
  projectIdentifier?: string;
  selectedId?: string | null;
  checkedIds: Set<string>;
  generatingIds: Set<string>;
  webFolderNames?: Record<string, string>;
  renderExpanded?: (subFunction: WebSubFunction) => React.ReactNode;
  onSelectSubFunction: (subFunctionId: string) => void;
  onRenameSubFunction?: (subFunction: WebSubFunction) => void;
  onMoveSubFunction?: (subFunction: WebSubFunction) => void;
  onDeleteSubFunction?: (subFunction: WebSubFunction) => void;
  onInlineRename?: (subFunctionId: string, newDisplayName: string) => Promise<void> | void;
  onToggleChecked: (subFunctionId: string, checked: boolean) => void;
  onGenerateTests: (subFunction: WebSubFunction) => void;
  sortingDisabled: boolean;
}

// 2026-11-10:行组件必须是模块级组件。旧版把它定义在 WebSubFunctionList 内部,
// 每次父组件重渲染都生成"新的组件类型",React 把整行 unmount+remount,
// 聚合在行内的成果物面板被无限重挂载,永远停在"加载中"(该天的手风琴 bug 根因)。
function DraggableSubFunctionRow({
  subFunction,
  projectIdentifier,
  selectedId,
  checkedIds,
  generatingIds,
  webFolderNames,
  renderExpanded,
  onSelectSubFunction,
  onRenameSubFunction,
  onMoveSubFunction,
  onDeleteSubFunction,
  onInlineRename,
  onToggleChecked,
  onGenerateTests,
  sortingDisabled,
}: DraggableSubFunctionRowProps) {
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({ id: subFunction.id, disabled: sortingDisabled });

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  };

  // 双击行内编辑显示名称
  const [editing, setEditing] = React.useState(false);
  const [editValue, setEditValue] = React.useState("");
  const [saving, setSaving] = React.useState(false);

  const beginEdit = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!onInlineRename) return;
    setEditValue(subFunction.display_name || "");
    setEditing(true);
  };

  // 行内铅笔入口:避免与「双击行=打开子功能列表」冲突

  const cancelEdit = () => {
    setEditing(false);
    setEditValue("");
  };

  const saveEdit = async () => {
    const value = editValue.trim();
    if (!value || value === subFunction.display_name || !onInlineRename) {
      cancelEdit();
      return;
    }
    try {
      setSaving(true);
      await onInlineRename(subFunction.id, value);
      setEditing(false);
      setEditValue("");
    } catch {
      // toast 由上层处理,保持编辑态供重试
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      ref={setNodeRef}
      style={style}
      className={cn(
        "group border-b hover:bg-muted/50 transition-colors cursor-pointer",
        selectedId === subFunction.id && "bg-muted/30",
        isDragging && "opacity-50"
      )}
      onClick={() => onSelectSubFunction(subFunction.id)}
    >
      {/* 2026-11-08 笔记本紧凑: p-4 gap-3 -> p-2.5 2xl:p-3 gap-2 2xl:gap-3,
          拖动手柄窄屏 opacity-40 常显(触摸板也能拖), 图标/字符整体降档 */}
      <div className="flex items-center gap-2 2xl:gap-3 p-2.5 2xl:p-3">
        {/* 勾选 */}
        <Checkbox
          checked={checkedIds.has(subFunction.id)}
          onCheckedChange={(checked) => onToggleChecked(subFunction.id, checked === true)}
          onClick={(e) => e.stopPropagation()}
          aria-label={`选择 ${subFunction.display_name}`}
          className="shrink-0"
        />

        {/* 手柄支持鼠标和键盘：空格/回车拾取，方向键移动，再次确认保存。 */}
        {!sortingDisabled && (
          <button
            type="button"
            {...attributes}
            {...listeners}
            aria-label={`上下移动场景：${subFunction.display_name}`}
            aria-describedby="scenario-sort-instructions"
            title="拖动上下排序；也可按空格或回车后使用方向键"
            onClick={(event) => event.stopPropagation()}
            className="inline-flex h-7 w-6 shrink-0 cursor-grab items-center justify-center rounded text-muted-foreground opacity-60 transition-opacity hover:bg-accent hover:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing"
          >
            <GripVertical className="h-4 w-4" />
          </button>
        )}

        {/* 状态指示器 */}
        <div className="flex-shrink-0">
          {subFunction.total_test_cases > 0 ? (
            <CheckCircle2 className="h-4 w-4 2xl:h-5 2xl:w-5 text-green-500" />
          ) : (
            <Clock className="h-4 w-4 2xl:h-5 2xl:w-5 text-muted-foreground" />
          )}
        </div>

        {/* 主要信息 */}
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
                    saveEdit();
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    cancelEdit();
                  }
                }}
                onBlur={() => {
                  if (!saving) saveEdit();
                }}
                onClick={(e) => e.stopPropagation()}
                onDoubleClick={(e) => e.stopPropagation()}
                className="h-7 text-sm font-medium max-w-[260px]"
              />
            ) : (
              <>
                <h4 className="text-[13px] 2xl:text-sm font-medium truncate">
                  {subFunction.display_name}
                </h4>
                {onInlineRename && (
                  <button
                    type="button"
                    onClick={beginEdit}
                    aria-label={`编辑 ${subFunction.display_name} 名称`}
                    className="h-5 w-5 2xl:h-6 2xl:w-6 inline-flex items-center justify-center rounded-md text-muted-foreground opacity-40 hover:opacity-100 hover:bg-accent hover:text-foreground transition-opacity shrink-0"
                  >
                    <Pencil className="h-3 w-3 2xl:h-3.5 2xl:w-3.5" />
                  </button>
                )}
              </>
            )}
            <Badge
              className={cn("text-[11px] 2xl:text-xs", getTestTypeColor(subFunction.test_type))}
            >
              {subFunction.test_type}
            </Badge>
            <Badge
              className={cn("text-[11px] 2xl:text-xs", getPriorityColor(subFunction.priority))}
            >
              {subFunction.priority}
            </Badge>
          </div>
          <div className="flex items-center gap-2 2xl:gap-3 text-[11px] 2xl:text-xs text-muted-foreground">
            <span className="font-mono">{subFunction.identifier}</span>
            <span>•</span>
            <span className="truncate">{subFunction.description}</span>
            {subFunction.folder_id && webFolderNames?.[subFunction.folder_id] && (
              <>
                <span>•</span>
                <Badge variant="outline" className="text-[11px] 2xl:text-xs font-normal shrink-0">
                  <Folder className="mr-1 h-3 w-3" />
                  {webFolderNames[subFunction.folder_id]}
                </Badge>
              </>
            )}
          </div>
        </div>

        {/* 测试用例数:窄视口隐藏,让三点按钮不被裁 */}
        <div className="flex-shrink-0 text-right hidden lg:block">
          <div className="flex items-center gap-1 text-[13px] 2xl:text-sm">
            <FileCode className="h-3 w-3 text-muted-foreground" />
            <span>{subFunction.total_test_cases}</span>
          </div>
          <div className="text-[11px] 2xl:text-xs text-muted-foreground">测试用例</div>
        </div>

        {/* 操作菜单:即便窄视口也必须保留(关键交互入口) */}
        <DropdownMenu>
          <DropdownMenuTrigger asChild onClick={(e) => e.stopPropagation()}>
            <Button
              variant="ghost"
              size="icon"
              className="h-6 w-6 2xl:h-7 2xl:w-7 shrink-0 opacity-100 md:opacity-60 md:group-hover:opacity-100"
              aria-label={`场景操作：${subFunction.display_name}`}
            >
              <MoreVertical className="h-3.5 w-3.5 2xl:h-4 2xl:w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem
              onClick={(e) => {
                e.stopPropagation();
                onRenameSubFunction?.(subFunction);
              }}
            >
              <Pencil className="mr-2 h-4 w-4" />
              重命名
            </DropdownMenuItem>
            <DropdownMenuItem
              onClick={(e) => {
                e.stopPropagation();
                onMoveSubFunction?.(subFunction);
              }}
            >
              <FolderInput className="mr-2 h-4 w-4" />
              移动到文件夹
            </DropdownMenuItem>
            {onDeleteSubFunction && (
              <DropdownMenuItem
                className="text-red-600 focus:text-red-600"
                onClick={(e) => {
                  e.stopPropagation();
                  onDeleteSubFunction(subFunction);
                }}
              >
                <Trash2 className="mr-2 h-4 w-4" />
                删除场景
              </DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuItem
              disabled={!projectIdentifier || generatingIds.has(subFunction.id)}
              onClick={(e) => {
                e.stopPropagation();
                onGenerateTests(subFunction);
              }}
            >
              <Sparkles className="mr-2 h-4 w-4 text-purple-500" />
              {generatingIds.has(subFunction.id) ? "AI 生成中..." : "AI 生成测试"}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={(e) => e.stopPropagation()}>
              <CheckCircle2 className="mr-2 h-4 w-4" />
              查看详情
            </DropdownMenuItem>
            <DropdownMenuItem onClick={(e) => e.stopPropagation()}>
              查看测试用例
            </DropdownMenuItem>
            <DropdownMenuItem onClick={(e) => e.stopPropagation()}>
              运行测试
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {/* 手风琴:选中场景详情+测试成果物在场景行正下方展开;
          stopPropagation 防止区内点击触发外层行 onClick 把面板又收起 */}
      {selectedId === subFunction.id && renderExpanded && (
        <div
          className="border-t bg-muted/15 px-3 py-3"
          onClick={(e) => e.stopPropagation()}
        >
          {renderExpanded(subFunction)}
        </div>
      )}
    </div>
  );}

export function WebSubFunctionList({
  projectIdentifier,
  subFunctions,
  loading,
  selectedId,
  onSelectSubFunction,
  onRenameSubFunction,
  onMoveSubFunction,
  onDeleteSubFunction,
  onBatchMoveSubFunctions,
  onInlineRename,
  webFolderNames,
  onGeneratedTests,
  renderExpanded,
  pagination,
  webExecutionMode = "headless",
  onReorderSubFunctions,
  sortingDisabled = false,
  sortingLabel = "拖动场景手柄可调整顺序，松手后自动保存",
}: WebSubFunctionListProps) {
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const [localSubFunctions, setLocalSubFunctions] = React.useState<WebSubFunction[]>(
    subFunctions || []
  );
  const [checkedIds, setCheckedIds] = React.useState<Set<string>>(new Set());
  const [generatingIds, setGeneratingIds] = React.useState<Set<string>>(new Set());
  const [sorting, setSorting] = React.useState(false);
  const reorderRef = React.useRef(onReorderSubFunctions);
  const sortingBusy = sortingDisabled || sorting || !onReorderSubFunctions;

  React.useEffect(() => {
    reorderRef.current = onReorderSubFunctions;
  }, [onReorderSubFunctions]);

  const saveSortOrder = async (previous: WebSubFunction[], next: WebSubFunction[]) => {
    const reorder = reorderRef.current;
    if (!reorder || sorting) return;
    try {
      setSorting(true);
      await reorder(next.map((scene) => scene.id));
      toast.success("场景顺序已保存");
    } catch (error) {
      setLocalSubFunctions(previous);
      // 空数组仅表示刷新，不发送排序请求，避免失败响应被误当作保存。
      await reorder([]).catch(() => undefined);
      toast.error(error instanceof Error ? error.message : "保存顺序失败，请刷新后重试");
    } finally {
      setSorting(false);
      setActiveId(null);
    }
  };

  const handleGenerateTests = async (subFunction: WebSubFunction) => {
    if (!projectIdentifier) {
      toast.error("未传入 projectIdentifier,无法触发 AI 生成");
      return;
    }
    if (generatingIds.has(subFunction.id)) return;

    const tid = toast.loading(
      `正在为「${subFunction.display_name}」以${webExecutionMode === "headful" ? "可见 Chrome" : "无头"}模式生成测试，完成后将正式试跑...`,
      { duration: 600_000 }
    );
    setGeneratingIds((prev) => new Set(prev).add(subFunction.id));
    try {
      const resp = await generateTestsForSubFunction(
        projectIdentifier,
        subFunction.id,
        { web_execution_mode: webExecutionMode }
      );
      toast.success(
        `为「${subFunction.display_name}」保存 ${resp.total_test_cases_added} 条测试用例。请在下方查看成果物和本次试跑结果。`,
        { id: tid, duration: 3000 }
      );
      onGeneratedTests?.(subFunction.id);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`AI 生成失败: ${msg}`, { id: tid, duration: 5000 });
    } finally {
      setGeneratingIds((prev) => {
        const next = new Set(prev);
        next.delete(subFunction.id);
        return next;
      });
    }
  };

  // 同步外部 subFunctions 到本地状态
  React.useEffect(() => {
    if (!activeId && !sorting) {
      setLocalSubFunctions(subFunctions || []);
    }
    // 列表变化后清掉已不存在的勾选项
    setCheckedIds((prev) => {
      const live = new Set((subFunctions || []).map((sf) => sf.id));
      const next = new Set([...prev].filter((id) => live.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [subFunctions, activeId, sorting]);

  const toggleChecked = (id: string, checked: boolean) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const allChecked =
    localSubFunctions.length > 0 && localSubFunctions.every((sf) => checkedIds.has(sf.id));

  const toggleAll = (checked: boolean) => {
    setCheckedIds(checked ? new Set(localSubFunctions.map((sf) => sf.id)) : new Set());
  };

  // 配置拖动传感器
  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 8,
      },
    }),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  );

  // 拖动开始
  const handleDragStart = (event: DragStartEvent) => {
    setActiveId(event.active.id as string);
  };

  // 拖动结束
  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    setActiveId(null);
    if (!over || active.id === over.id || sortingBusy) return;

    const previous = localSubFunctions;
    const oldIndex = previous.findIndex((item) => item.id === active.id);
    const newIndex = previous.findIndex((item) => item.id === over.id);
    if (oldIndex < 0 || newIndex < 0) return;
    const next = arrayMove(previous, oldIndex, newIndex);
    setLocalSubFunctions(next);
    void saveSortOrder(previous, next);
  };

  const handleDragCancel = () => {
    setActiveId(null);
    setLocalSubFunctions(subFunctions || []);
  };


  return (
    <div className="flex h-full flex-col">
      {/* 批量工具条 */}
      {localSubFunctions.length > 0 && (
        <div className="flex items-center gap-3 border-b px-4 py-2 bg-muted/10">
          <Checkbox
            checked={allChecked}
            onCheckedChange={(checked) => toggleAll(checked === true)}
            aria-label="全选"
          />
          <span className="text-sm text-muted-foreground">
            {checkedIds.size > 0 ? `已选 ${checkedIds.size} 项` : "全选"}
          </span>
          <div className="flex-1" />
          {checkedIds.size > 0 && (
            <>
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  onBatchMoveSubFunctions?.(
                    localSubFunctions.filter((sf) => checkedIds.has(sf.id))
                  )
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

      {localSubFunctions.length > 1 && (
        <div
          id="scenario-sort-instructions"
          role="status"
          className="border-b bg-muted/10 px-4 py-1.5 text-xs text-muted-foreground"
        >
          {sorting ? "正在保存场景顺序，请稍候…" : sortingLabel}
          {!sortingDisabled && "；键盘可按空格或回车拾取，方向键移动"}
        </div>
      )}

      {/* 列表 */}
      {/* Radix Viewport 内有 min-width:100%;display:table 的 sizing div:table 会按内容
          固有最大宽度(truncate 的 nowrap 文本=全文宽)撑开,AI 面板挤压时行尾三点被
          overflow 裁掉;display:block 让子代回到槽位宽度,truncate 才生效 */}
      <ScrollArea className="flex-1 [&_[data-radix-scroll-area-viewport]>div]:!block">
        {loading ? (
          <div className="flex h-64 items-center justify-center">
            <div className="text-muted-foreground">加载中...</div>
          </div>
        ) : subFunctions.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-4 py-16">
            <FileCode className="h-16 w-16 text-muted-foreground/30" />
            <div className="text-center">
              <h3 className="text-lg font-semibold mb-2">暂无子功能</h3>
              <p className="text-sm text-muted-foreground">
                请先创建 Web 功能，然后为其添加子功能
              </p>
            </div>
          </div>
        ) : (
          <DndContext
            sensors={sensors}
            collisionDetection={closestCenter}
            onDragStart={handleDragStart}
            onDragEnd={handleDragEnd}
            onDragCancel={handleDragCancel}
          >

            <SortableContext
              items={localSubFunctions.map((sf) => sf.id)}
              strategy={verticalListSortingStrategy}
            >
              {localSubFunctions.map((subFunction) => (
                <DraggableSubFunctionRow
                  key={subFunction.id}
                  subFunction={subFunction}
                  projectIdentifier={projectIdentifier}
                  selectedId={selectedId}
                  checkedIds={checkedIds}
                  generatingIds={generatingIds}
                  webFolderNames={webFolderNames}
                  renderExpanded={renderExpanded}
                  onSelectSubFunction={onSelectSubFunction}
                  onRenameSubFunction={onRenameSubFunction}
                  onMoveSubFunction={onMoveSubFunction}
                  onDeleteSubFunction={onDeleteSubFunction}
                  onInlineRename={onInlineRename}
                  onToggleChecked={toggleChecked}
                  onGenerateTests={handleGenerateTests}
                  sortingDisabled={sortingBusy}
                />
              ))}
            </SortableContext>

            {/* 拖动覆盖层 */}
            <DragOverlay>
              {activeId ? (
                <div className="rounded-md bg-accent p-3 shadow-lg">
                  <span className="text-sm font-medium">
                    {localSubFunctions.find((sf) => sf.id === activeId)
                      ?.display_name}
                  </span>
                </div>
              ) : null}
            </DragOverlay>
          </DndContext>
        )}
      </ScrollArea>

      {/* 分页 */}
      {pagination && pagination.total > pagination.pageSize && (
        <div className="flex items-center justify-between border-t px-4 py-3 bg-muted/20">
          <div className="text-sm text-muted-foreground">
            显示 {(pagination.page - 1) * pagination.pageSize + 1} -{" "}
            {Math.min(pagination.page * pagination.pageSize, pagination.total)}{" "}
            / {pagination.total} 条
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={pagination.page === 1}
              onClick={() => pagination.onPageChange(pagination.page - 1)}
            >
              <ChevronLeft className="h-4 w-4" />
              上一页
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={
                pagination.page >=
                Math.ceil(pagination.total / pagination.pageSize)
              }
              onClick={() => pagination.onPageChange(pagination.page + 1)}
            >
              下一页
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

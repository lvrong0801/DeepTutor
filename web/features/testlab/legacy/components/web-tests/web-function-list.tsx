"use client";

import * as React from "react";
import {
  Search,
  Plus,
  MoreVertical,
  Pencil,
  Trash2,
  ChevronLeft,
  ChevronRight,
  GripVertical,
  Globe,
  FileText,
  FolderInput,
} from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { toast } from "sonner";
import type { WebFunction } from "@/features/testlab/legacy/lib/api/web-functions";
import {
  DndContext,
  DragOverlay,
  closestCenter,
  PointerSensor,
  useSensor,
  useSensors,
  DragStartEvent,
  DragEndEvent,
} from "@dnd-kit/core";
import {
  useSortable,
  SortableContext,
  verticalListSortingStrategy,
  arrayMove,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";

interface WebFunctionListProps {
  webFunctions: WebFunction[];
  loading: boolean;
  selectedIds: Set<string>;
  onSelectIds: (ids: Set<string>) => void;
  onBulkDelete?: () => void;
  onBatchRun?: () => void;
  onViewWebFunction: (webFunction: WebFunction) => void;
  onDeleteWebFunction?: (webFunction: WebFunction) => void;
  onRenameWebFunction?: (webFunction: WebFunction) => void;
  onMoveWebFunction?: (webFunction: WebFunction) => void;
  folderName?: string;
  pagination?: {
    page: number;
    pageSize: number;
    total: number;
    onPageChange: (page: number) => void;
  };
}

export function WebFunctionList({
  webFunctions,
  loading,
  selectedIds,
  onSelectIds,
  onBulkDelete,
  onBatchRun,
  onViewWebFunction,
  onDeleteWebFunction,
  onRenameWebFunction,
  onMoveWebFunction,
  folderName,
  pagination,
}: WebFunctionListProps) {
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const [localWebFunctions, setLocalWebFunctions] = React.useState<WebFunction[]>(
    webFunctions || []
  );

  // 同步外部webFunctions到本地状态
  React.useEffect(() => {
    setLocalWebFunctions(webFunctions || []);
  }, [webFunctions]);

  // 配置拖动传感器
  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 8,
      },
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

    if (!over || active.id === over.id) {
      return;
    }

    setLocalWebFunctions((items) => {
      const oldIndex = items.findIndex((item) => item.id === active.id);
      const newIndex = items.findIndex((item) => item.id === over.id);
      const newItems = arrayMove(items, oldIndex, newIndex);

      toast.success("Web功能顺序已更新");

      return newItems;
    });
  };

  // 全选/取消全选
  const handleSelectAll = (checked: boolean) => {
    if (checked) {
      onSelectIds(new Set(localWebFunctions.map((wf) => wf.id)));
    } else {
      onSelectIds(new Set());
    }
  };

  // 单选
  const handleSelect = (id: string, checked: boolean) => {
    const newIds = new Set(selectedIds);
    if (checked) {
      newIds.add(id);
    } else {
      newIds.delete(id);
    }
    onSelectIds(newIds);
  };

  const isAllSelected =
    localWebFunctions.length > 0 && selectedIds.size === localWebFunctions.length;
  const isPartialSelected =
    selectedIds.size > 0 && selectedIds.size < localWebFunctions.length;

  // 可拖动的Web功能行组件
  const DraggableWebFunctionRow = ({
    webFunction,
  }: {
    webFunction: WebFunction;
  }) => {
    const {
      attributes,
      listeners,
      setNodeRef,
      transform,
      transition,
      isDragging,
    } = useSortable({ id: webFunction.id });

    const style = {
      transform: CSS.Transform.toString(transform),
      transition,
      opacity: isDragging ? 0.5 : 1,
    };

    return (
      <tr
        ref={setNodeRef}
        style={style}
        className={cn(
          "group border-b hover:bg-muted/50 transition-colors",
          selectedIds.has(webFunction.id) && "bg-muted/30"
        )}
      >
        {/* 2026-11-08 紧凑重构:
            - cell padding p-3 -> p-2 2xl:p-3 (笔记本每行省 8px)
            - 三点列取消 sticky 改 text-right, 不盖在数据上
            - 拖动手柄窄屏也常驻 opacity-40, 不再 hover-only (触屏/触摸板也能拖)
            - 三点按钮窄屏 opacity-100, 大屏渐显 */}
        <td className="p-2 2xl:p-3">
          <div className="flex items-center gap-1">
            <div
              {...attributes}
              {...listeners}
              className="cursor-grab active:cursor-grabbing opacity-40 hover:opacity-100 transition-opacity"
            >
              <GripVertical className="h-3.5 w-3.5 2xl:h-4 2xl:w-4 text-muted-foreground" />
            </div>
            <Checkbox
              checked={selectedIds.has(webFunction.id)}
              onCheckedChange={(checked) =>
                handleSelect(webFunction.id, checked as boolean)
              }
              aria-label={`选择 ${webFunction.display_name}`}
            />
          </div>
        </td>
        <td className="p-2 2xl:p-3 overflow-hidden">
          <button
            onClick={() => onViewWebFunction(webFunction)}
            className="truncate text-left text-[13px] 2xl:text-sm font-medium hover:text-primary block w-full"
          >
            {webFunction.display_name}
          </button>
        </td>
        <td className="p-2 2xl:p-3 overflow-hidden">
          <span className="text-[13px] 2xl:text-sm text-muted-foreground truncate block">
            {webFunction.identifier}
          </span>
        </td>
        <td className="p-2 2xl:p-3 overflow-hidden hidden md:table-cell">
          {webFunction.business_module && (
            <Badge variant="outline" className="truncate text-[11px] 2xl:text-xs">
              {webFunction.business_module}
            </Badge>
          )}
        </td>
        <td className="p-2 2xl:p-3 overflow-hidden hidden lg:table-cell">
          <div className="flex items-center gap-1 text-[13px] 2xl:text-sm">
            <FileText className="h-3 w-3 text-muted-foreground" />
            <span>{webFunction.total_sub_functions}</span>
          </div>
        </td>
        <td className="p-2 2xl:p-3 overflow-hidden hidden lg:table-cell">
          <div className="flex items-center gap-1 text-[13px] 2xl:text-sm">
            <Globe className="h-3 w-3 text-muted-foreground" />
            <span>{webFunction.total_test_cases}</span>
          </div>
        </td>
        <td className="p-2 2xl:p-3 hidden xl:table-cell">
          <span className="text-[13px] 2xl:text-sm text-muted-foreground whitespace-nowrap">
            {new Date(webFunction.created_at).toLocaleDateString("zh-CN", {
              year: "numeric",
              month: "2-digit",
              day: "2-digit",
            })}
          </span>
        </td>
        <td className="p-1 2xl:p-2 text-right">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className="h-6 w-6 2xl:h-7 2xl:w-7 opacity-100 md:opacity-60 md:group-hover:opacity-100"
              >
                <MoreVertical className="h-3.5 w-3.5 2xl:h-4 2xl:w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onClick={() => onViewWebFunction(webFunction)}>
                <Globe className="mr-2 h-4 w-4" />
                查看子功能
              </DropdownMenuItem>
              {onRenameWebFunction && (
                <DropdownMenuItem onClick={() => onRenameWebFunction(webFunction)}>
                  <Pencil className="mr-2 h-4 w-4" />
                  重命名
                </DropdownMenuItem>
              )}
              {onMoveWebFunction && (
                <DropdownMenuItem onClick={() => onMoveWebFunction(webFunction)}>
                  <FolderInput className="mr-2 h-4 w-4" />
                  移动到文件夹
                </DropdownMenuItem>
              )}
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="text-destructive focus:text-destructive"
                onClick={() => onDeleteWebFunction && onDeleteWebFunction(webFunction)}
              >
                <Trash2 className="mr-2 h-4 w-4" />
                删除
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </td>
      </tr>
    );
  };

  return (
    <div className="flex flex-col">
      {/* 批量操作栏 */}
      {selectedIds.size > 0 && (
        <div className="flex items-center gap-3 border-b bg-muted/50 px-4 py-2">
          <span className="text-sm text-muted-foreground">
            已选择 {selectedIds.size} 项
          </span>
          <Button variant="outline" size="sm" onClick={onBatchRun}>
            批量运行
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="text-destructive hover:bg-destructive hover:text-destructive-foreground"
            onClick={onBulkDelete}
          >
            <Trash2 className="mr-2 h-4 w-4" />
            批量删除
          </Button>
        </div>
      )}

      {/* 列表 */}
      {/* 同上:Radix sizing div(display:table)会把内容撑到固有最大宽度,挤压时行尾按钮被裁 */}
      <ScrollArea className="min-h-0 [&_[data-radix-scroll-area-viewport]>div]:!block">
        {loading ? (
          <div className="flex h-64 items-center justify-center">
            <div className="text-muted-foreground">加载中...</div>
          </div>
        ) : webFunctions.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-6 py-12">
            {/* 图标 */}
            <div className="flex h-16 w-16 items-center justify-center rounded-lg border-2 border-dashed border-muted-foreground/30">
              <Globe className="h-8 w-8 text-muted-foreground/50" />
            </div>

            {/* 标题和描述 */}
            <div className="text-center">
              <h3 className="text-lg font-semibold">添加Web功能</h3>
              <p className="text-sm text-muted-foreground">
                您可以通过上方工具栏中的"新建"或"AI生成"按钮创建Web功能
              </p>
            </div>

            {/* 操作提示 */}
            <div className="text-sm text-muted-foreground mt-4">
              提示：选择文件夹后可以筛选显示的功能
            </div>
          </div>
        ) : (
          <DndContext
            sensors={sensors}
            collisionDetection={closestCenter}
            onDragStart={handleDragStart}
            onDragEnd={handleDragEnd}
          >
            {/* 2026-11-08 笔记本紧凑重构:
                - min-w 分级: lg 视口 700px 即可(隐藏 lg/xl 列), xl 740px, 2xl 880px
                - 列宽按断点缩量, 标题字号 11-12px
                - 三点列 w-12 text-right (不再 sticky) */}
            <div className="overflow-x-auto">
            <table className="w-full min-w-[700px] xl:min-w-[780px] 2xl:min-w-[880px] table-fixed">
              <thead className="sticky top-0 bg-card">
                <tr className="border-b text-left text-[11px] 2xl:text-xs font-medium uppercase text-muted-foreground">
                  <th className="w-10 2xl:w-12 p-2 2xl:p-3">
                    <Checkbox
                      checked={isAllSelected}
                      onCheckedChange={handleSelectAll}
                      aria-label="全选"
                    />
                  </th>
                  <th className="w-36 2xl:w-44 p-2 2xl:p-3">显示名称</th>
                  <th className="w-24 2xl:w-28 p-2 2xl:p-3">标识符</th>
                  <th className="w-20 2xl:w-24 p-2 2xl:p-3 hidden md:table-cell">业务模块</th>
                  <th className="w-16 2xl:w-20 p-2 2xl:p-3 hidden lg:table-cell">子功能数</th>
                  <th className="w-16 2xl:w-20 p-2 2xl:p-3 hidden lg:table-cell">用例数</th>
                  <th className="w-28 2xl:w-32 p-2 2xl:p-3 hidden xl:table-cell">创建时间</th>
                  <th className="w-12 p-2 2xl:p-3 text-right"></th>
                </tr>
              </thead>
              <SortableContext
                items={localWebFunctions.map((wf) => wf.id)}
                strategy={verticalListSortingStrategy}
              >
                <tbody>
                  {localWebFunctions.map((webFunction) => (
                    <DraggableWebFunctionRow
                      key={webFunction.id}
                      webFunction={webFunction}
                    />
                  ))}
                </tbody>
              </SortableContext>
            </table>
            </div>

            {/* 拖动覆盖层 */}
            <DragOverlay>
              {activeId ? (
                <div className="rounded-md bg-accent p-3 shadow-lg">
                  <span className="text-sm font-medium">
                    {
                      localWebFunctions.find((wf) => wf.id === activeId)
                        ?.display_name
                    }
                  </span>
                </div>
              ) : null}
            </DragOverlay>
          </DndContext>
        )}
      </ScrollArea>

      {/* 分页 */}
      {pagination && pagination.total > pagination.pageSize && (
        <div className="flex items-center justify-end border-t px-4 py-3 gap-2">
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

"use client";

/** 完整分组拖动外壳：行/表格行/卡片共用，绝不把分页切片作为保存范围。 */
import * as React from "react";
import { GripVertical } from "lucide-react";
import { toast } from "sonner";
import {
  DndContext,
  DragOverlay,
  closestCenter,
  PointerSensor,
  KeyboardSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
  type KeyboardCoordinateGetter,
} from "@dnd-kit/core";
import {
  SortableContext,
  arrayMove,
  useSortable,
  sortableKeyboardCoordinates,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { cn } from "@/features/testlab/legacy/lib/utils";

const sortInstructionsId = "testlab-scenario-sort-instructions";

export function useScenarioSorting<T extends { id: string; sort_order: number | null }>({
  scenarios,
  saveOrder,
  disabled = false,
  visibleIds,
}: {
  scenarios: T[];
  saveOrder?: (orderedIds: string[]) => Promise<T[] | undefined>;
  disabled?: boolean;
  visibleIds?: string[];
}) {
  const [local, setLocal] = React.useState<T[]>(scenarios);
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const localRef = React.useRef(local);
  const scenariosRef = React.useRef(scenarios);
  const propsVersionRef = React.useRef(0);
  const saveOrderRef = React.useRef(saveOrder);
  const visibleIdsRef = React.useRef(visibleIds);
  const boundaryStepRef = React.useRef<-1 | 0 | 1>(0);
  const pendingRef = React.useRef(false);
  localRef.current = local;
  scenariosRef.current = scenarios;
  saveOrderRef.current = saveOrder;
  visibleIdsRef.current = visibleIds;
  React.useEffect(() => {
    propsVersionRef.current += 1;
    if (pendingRef.current) return;
    const unchanged = localRef.current.length === scenarios.length
      && scenarios.every((scene, index) => scene === localRef.current[index]);
    if (!unchanged) setLocal(scenarios);
  }, [scenarios, saving]);

  const keyboardCoordinates = React.useCallback<KeyboardCoordinateGetter>((event, args) => {
    const coordinates = sortableKeyboardCoordinates(event, args);
    if (coordinates || boundaryStepRef.current !== 0) return coordinates;

    const step = event.code === "ArrowUp" ? -1 : event.code === "ArrowDown" ? 1 : 0;
    const ids = visibleIdsRef.current;
    const full = localRef.current;
    const activeId = String(args.active);
    const visibleIndex = ids?.indexOf(activeId) ?? -1;
    const index = full.findIndex((scene) => scene.id === activeId);
    if (step && visibleIndex === (step < 0 ? 0 : (ids?.length ?? 0) - 1)
      && index >= 0 && full[index + step]) {
      // 相邻项未渲染时给一个微小位移，只在本页边缘记录键盘的一步跨界意图。
      boundaryStepRef.current = step;
      event.preventDefault();
      return { x: args.currentCoordinates.x, y: args.currentCoordinates.y + step };
    }
    return coordinates;
  }, []);
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: keyboardCoordinates }),
  );
  const commitOrder = React.useCallback(async (previous: T[], next: T[]) => {
    // 同步落闩，避免快速连续拖动复用同一批旧位置；props effect 稍后才能继续同步。
    if (pendingRef.current) return;
    pendingRef.current = true;
    const initialPropsVersion = propsVersionRef.current;
    setLocal(next);
    setSaving(true);
    try {
      const confirmed = await saveOrderRef.current!(next.map((scene) => scene.id));
      if (!Array.isArray(confirmed)) {
        throw new Error("服务端未返回可确认的场景顺序，已重新读取");
      }
      setLocal(confirmed);
      toast.success("场景顺序已保存");
    } catch (error) {
      setLocal(previous);
      try {
        const refreshed = await saveOrderRef.current?.([]);
        if (Array.isArray(refreshed)) setLocal(refreshed);
      } catch (refreshError) {
        console.error("场景顺序保存失败后的重新读取也失败:", refreshError);
      }
      toast.error(error instanceof Error && error.message ? error.message : "保存场景顺序失败");
    } finally {
      pendingRef.current = false;
      // 重取期间到达的旧 props 不再生效；新的真实父级变更才允许随后同步。
      if (propsVersionRef.current === initialPropsVersion) propsVersionRef.current = 0;
      setSaving(false);
    }
  }, []);
  const onDragStart = React.useCallback(({ active }: DragStartEvent) => {
    boundaryStepRef.current = 0;
    if (saving || disabled || !saveOrder) return;
    setActiveId(String(active.id));
  }, [disabled, saveOrder, saving]);
  const onDragEnd = React.useCallback(async ({ active, over }: DragEndEvent) => {
    const step = boundaryStepRef.current;
    boundaryStepRef.current = 0;
    setActiveId(null);
    if (saving || disabled || !saveOrder || (step === 0 && (!over || active.id === over.id))) return;
    const previous = localRef.current;
    const from = previous.findIndex((scene) => scene.id === active.id);
    const originalFrom = Number(active.data.current?.sortable?.index ?? from);
    if (from < 0 || !Number.isInteger(originalFrom)) return;
    const to = step === 0
      ? previous.findIndex((scene) => scene.id === over?.id)
      : from + step;
    if (to < 0 || to >= previous.length || to === from) return;
    const next = arrayMove(previous, from, to);
    await commitOrder(previous, next);
  }, [commitOrder, disabled, saveOrder, saving]);

  return {
    local,
    saving,
    visibleIdsRef,
    sorting: Boolean(saveOrder && !disabled && local.length > 1),
    dndProps: {
      sensors,
      collisionDetection: closestCenter,
      onDragStart,
      onDragEnd,
      onDragCancel: () => {
        boundaryStepRef.current = 0;
        setActiveId(null);
      },
    },
    activeScenario: local.find((scene) => scene.id === activeId) ?? null,
  };
}

export type ScenarioDndContextProps = ReturnType<typeof useScenarioSorting>["dndProps"];

export function ScenarioDndContext({
  children,
  activeLabel,
  className,
  ...props
}: ScenarioDndContextProps & {
  children: React.ReactNode;
  activeLabel?: string;
  className?: string;
}) {
  return (
    <DndContext {...props}>
      {children}
      <DragOverlay>
        {activeLabel ? (
          <div className={cn("rounded-md border bg-card p-3 text-sm font-medium shadow-lg", className)}>
            {activeLabel}
          </div>
        ) : null}
      </DragOverlay>
    </DndContext>
  );
}

export function ScenarioSortableItems({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}

export function useSortableScenarioItem(id: string, disabled = false) {
  const sortable = useSortable({ id, disabled });
  return {
    ...sortable,
    style: {
      transform: CSS.Transform.toString(sortable.transform),
      transition: sortable.transition,
      opacity: sortable.isDragging ? 0.5 : 1,
    },
  };
}

export function ScenarioDragHandle({
  name,
  attributes,
  listeners,
  disabled = false,
}: {
  name: string;
  attributes: ReturnType<typeof useSortable>["attributes"];
  listeners: ReturnType<typeof useSortable>["listeners"];
  disabled?: boolean;
}) {
  if (disabled) return null;
  return (
    <button
      type="button"
      {...attributes}
      {...listeners}
      aria-label={`上下移动场景：${name}`}
      aria-describedby={sortInstructionsId}
      title="拖动上下排序；也可按空格或回车后使用方向键"
      onClick={(event) => event.stopPropagation()}
      className="inline-flex h-7 w-6 shrink-0 cursor-grab items-center justify-center rounded text-muted-foreground opacity-60 transition-opacity hover:bg-accent hover:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing"
    >
      <GripVertical className="h-4 w-4" />
    </button>
  );
}

export function ScenarioSortStatus({ saving, enabled, disabledLabel }: {
  saving: boolean;
  enabled: boolean;
  disabledLabel?: string;
}) {
  return (
    <div
      id={sortInstructionsId}
      role="status"
      className="border-b bg-muted/10 px-4 py-1.5 text-xs text-muted-foreground"
    >
      {saving
        ? "正在保存场景顺序，请稍候…"
        : enabled
          ? "拖动场景手柄上下排序，松手保存，刷新仍保持；键盘可按空格或回车拾取，方向键移动"
          : disabledLabel || "请进入同一分组后排序，筛选、搜索或混合视图不保存顺序"}
    </div>
  );
}

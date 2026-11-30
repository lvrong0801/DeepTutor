"use client";

import * as React from "react";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { ScenarioSortStatus, useScenarioSorting } from "./scenario-dnd";

/** 完整组排序与显示分页解耦；DndContext 必须放在 table 外，SortableContext 才放在 tbody 内。 */
export function useSortableScenarioTable<T extends { id: string; sort_order: number | null }>({
  scenarios,
  page,
  pageSize,
  saveOrder,
  disabled,
}: {
  scenarios: T[];
  page: number;
  pageSize: number;
  saveOrder?: (ids: string[]) => Promise<T[] | undefined>;
  disabled?: boolean;
}) {
  const sorting = useScenarioSorting({ scenarios, saveOrder, disabled });
  const safePage = Math.min(page, Math.max(1, Math.ceil(sorting.local.length / pageSize)));
  const visible = sorting.local.slice((safePage - 1) * pageSize, safePage * pageSize);
  sorting.visibleIdsRef.current = visible.map((scene) => scene.id);
  return { sorting, visible };
}

export { ScenarioSortStatus };
export function ScenarioSortableTable<T extends { id: string; sort_order: number | null }>({
  scenarios,
  page,
  pageSize,
  saveOrder,
  disabled,
  disabledLabel,
  children,
}: {
  scenarios: T[];
  page: number;
  pageSize: number;
  saveOrder?: (ids: string[]) => Promise<T[] | undefined>;
  disabled?: boolean;
  disabledLabel?: string;
  children: (options: { visibleScenarios: T[]; sortingEnabled: boolean }) => React.ReactNode;
}) {
  const { sorting, visible } = useSortableScenarioTable({ scenarios, page, pageSize, saveOrder, disabled });
  return (
    <>
      <ScenarioSortStatus saving={sorting.saving} enabled={sorting.sorting} disabledLabel={disabledLabel} />
      <SortableContext items={visible.map((scene) => scene.id)} strategy={verticalListSortingStrategy}>
        {children({ visibleScenarios: visible, sortingEnabled: sorting.sorting && !sorting.saving })}
      </SortableContext>
    </>
  );
}

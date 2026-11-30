"use client";

import * as React from "react";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { ScenarioDndContext, ScenarioSortStatus, useScenarioSorting } from "./scenario-dnd";

export function ScenarioCardList<T extends { id: string; sort_order: number | null; name: string }>({
  scenarios,
  saveOrder,
  disabledLabel,
  children,
}: {
  scenarios: T[];
  saveOrder?: (ids: string[]) => Promise<T[] | undefined>;
  disabledLabel?: string;
  children: (scenario: T, sortingEnabled: boolean) => React.ReactNode;
}) {
  const sorting = useScenarioSorting({ scenarios, saveOrder });
  return (
    <>
      <ScenarioSortStatus saving={sorting.saving} enabled={sorting.sorting} disabledLabel={disabledLabel} />
      <ScenarioDndContext {...sorting.dndProps} activeLabel={sorting.activeScenario?.name}>
        <SortableContext items={sorting.local.map((scene) => scene.id)} strategy={verticalListSortingStrategy}>
          <div className="flex flex-col gap-3">
            {sorting.local.map((scene) => (
              <React.Fragment key={scene.id}>
                {children(scene, sorting.sorting && !sorting.saving)}
              </React.Fragment>
            ))}
          </div>
        </SortableContext>
      </ScenarioDndContext>
    </>
  );
}

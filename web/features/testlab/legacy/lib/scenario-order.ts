/** API / 性能 / Android 共用场景排序协议与客户端响应确认。 */

export type OrderableScenario = {
  id: string;
  sort_order: number | null;
};

export type ReorderScenario = (
  projectIdentifier: string,
  folderId: string | null,
  items: { id: string; sort_order: string | null }[],
) => Promise<unknown>;

export async function reorderAndConfirm<T extends OrderableScenario>(options: {
  projectIdentifier: string;
  folderId: string | null;
  previous: readonly T[];
  orderedIds: readonly string[];
  save: ReorderScenario;
}): Promise<T[]> {
  const { projectIdentifier, folderId, previous, orderedIds, save } = options;
  if (orderedIds.length === 0) throw new Error("空列表不是排序请求");
  if (orderedIds.length < 2 || orderedIds.length !== previous.length) {
    throw new Error("场景列表尚未完整加载，请刷新后再排序");
  }
  const oldPositions = new Map(previous.map((scene) => [scene.id, scene.sort_order]));
  if (oldPositions.size !== previous.length || new Set(orderedIds).size !== orderedIds.length) {
    throw new Error("排序列表包含重复场景，请刷新后重试");
  }
  if (orderedIds.some((id) => !oldPositions.has(id))) {
    throw new Error("排序列表与当前分组不一致，请刷新后重试");
  }
  const items = orderedIds.map((id) => {
    const position = oldPositions.get(id);
    return { id, sort_order: position === null ? null : String(position) };
  });

  const body: unknown = await save(projectIdentifier, folderId, items);
  // Android 使用 SuccessResponse 包装；API/性能沿用其原有未包装响应风格。
  const result = body && typeof body === "object" && "data" in body
    ? (body as { data: unknown }).data
    : body;
  const confirmed = result && typeof result === "object" && "items" in result
    ? (result as { items: unknown }).items
    : null;
  if (!Array.isArray(confirmed) || confirmed.length !== orderedIds.length) {
    throw new Error("服务端未返回完整的场景顺序，已恢复原显示并重新加载");
  }
  const positions = new Map<string, number>();
  confirmed.forEach((entry, index) => {
    if (!entry || typeof entry !== "object") {
      throw new Error("服务端场景顺序确认格式无效");
    }
    const item = entry as { id?: unknown; sort_order?: unknown };
    if (item.id !== orderedIds[index] || item.sort_order !== index + 1) {
      throw new Error("服务端场景顺序确认缺项或位置不连续");
    }
    if (positions.has(item.id as string) || !oldPositions.has(item.id as string)) {
      throw new Error("服务端场景顺序确认包含重复或越界场景");
    }
    positions.set(item.id as string, item.sort_order);
  });
  return previous
    .map((scene) => ({ ...scene, sort_order: positions.get(scene.id)! }))
    .sort((left, right) => left.sort_order! - right.sort_order!);
}

/** 全量加载并校验分页返回，未读全时禁止排序保存。 */
/** 全量加载通过独立强类型辅助函数暴露，避免 UI 使用 unknown。 */
export async function collectAllScenarioPages<T extends { id: string }>(
  loadPage: (page: number) => Promise<{ items: T[]; total: number }>,
): Promise<T[]> {
  const all: T[] = [];
  const seen = new Set<string>();
  for (let page = 1; page <= 1000; page += 1) {
    const result = await loadPage(page);
    if (!Array.isArray(result.items) || !Number.isInteger(result.total) || result.total < 0) {
      throw new Error("场景列表响应无效，无法保存排序");
    }
    for (const scene of result.items) {
      if (seen.has(scene.id)) throw new Error("场景列表翻页时发生重复，请刷新后重试");
      seen.add(scene.id);
      all.push(scene);
    }
    if (all.length === result.total) return all;
    if (result.items.length === 0) break;
  }
  throw new Error("场景列表尚未完整加载，不能保存分组排序");
}

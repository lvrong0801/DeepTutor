export interface WebScenarioSearchRecord {
  display_name?: string | null;
  name?: string | null;
  identifier?: string | null;
  description?: string | null;
  folderName?: string;
}

/** Case-insensitive contains within each readable field, then per-field subsequence matching. */
export function fuzzyScenarioMatch(query: string, scenario: WebScenarioSearchRecord): boolean {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return true;
  const characters = [...needle.replace(/\s+/g, "")];
  const fields = [
    scenario.display_name,
    scenario.name,
    scenario.identifier,
    scenario.description,
    scenario.folderName,
  ].filter((value): value is string => Boolean(value));
  return fields.some((field) => {
    const normalizedField = field.toLocaleLowerCase();
    if (normalizedField.includes(needle)) return true;
    // 不跨名称、编号、描述和分组拼字，避免 WSF-1040 借另一场景的 WSF-10xx 与其描述中的数字误命中。
    const compactField = normalizedField.replace(/\s+/g, "");
    let cursor = 0;
    return characters.every((character) => {
      const position = compactField.indexOf(character, cursor);
      if (position < 0) return false;
      cursor = position + character.length;
      return true;
    });
  });
}

export function filterWebScenarios<T extends WebScenarioSearchRecord & { folder_id?: string | null }>(
  scenarios: readonly T[],
  query: string,
  folderNames: Readonly<Record<string, string>> = {},
): T[] {
  if (!query.trim()) return [...scenarios];
  return scenarios.filter((scenario) => fuzzyScenarioMatch(query, {
    ...scenario,
    folderName: scenario.folder_id ? folderNames[scenario.folder_id] : undefined,
  }));
}

/** Fetch every page regardless of the currently selected folder or pagination. */
export async function loadAllWebScenarios<T extends { id: string }>(
  loadPage: (page: number) => Promise<{ items: T[]; total: number }>,
): Promise<T[]> {
  const result: T[] = [];
  const ids = new Set<string>();
  for (let page = 1; page < 1000; page += 1) {
    const response = await loadPage(page);
    if (!Array.isArray(response.items) || !Number.isInteger(response.total) || response.total < 0) {
      throw new Error("场景列表响应无法读取，请重试搜索");
    }
    for (const scenario of response.items) {
      if (ids.has(scenario.id)) throw new Error("场景列表出现重复，请重试搜索");
      ids.add(scenario.id);
      result.push(scenario);
    }
    if (result.length === response.total) return result;
    if (response.items.length === 0) break;
  }
  throw new Error("搜索场景未能完整加载，请重试");
}

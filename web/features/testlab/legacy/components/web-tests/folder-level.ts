/** Web 场景设计的目录深度为两级；其他复用文件夹树的模块不受限。 */
export function canCreateSubfolder(folderType: string, parentId?: string | null): boolean {
  return folderType !== "web_test" || parentId == null;
}

/** A legacy function wrapper sharing its folder name is not a second folder. */
export function visibleFolderFunctions<T extends { display_name?: string | null }>(
  folderName: string,
  functions: T[] | null | undefined,
): T[] {
  const name = folderName.trim();
  return (functions || []).filter((item) => String(item.display_name || "").trim() !== name);
}

"""Resolve project login data in the trusted worker, never in model context.

Explicitly selected data wins. Otherwise, a unique runtime account is used;
only when that is impossible is a relevant login script's runtime_get reference
consulted. Scripts are downloaded, parsed but never executed. Flow metadata is
safe to persist; passwords remain solely in Playwright's private secrets file.
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTest

USERNAME_FIELDS = frozenset({
    "username", "user", "account", "email", "login_name", "loginname", "手机号", "账号",
})
PASSWORD_FIELDS = frozenset({"password", "passwd", "pwd", "密码"})
TOKEN_FACTORY_HELPERS = frozenset({"TOKEN_FACTORY_LOGIN", "cached_login_state"})
# Only an explicit import in the target scene's saved suite can establish this
# cross-scene dependency. This is not permission to borrow a sibling login by
# name, role, project membership, or a same-origin credential alone.
DECLARED_AUTH_HELPERS = {
    "utils.super_admin_session": {"dataset": "50020-超级管理员", "flow": "token_factory"},
    # WSF-1046~1052 企业用户套件的受保护登录边界:脚本显式 import
    # utils.enterprise_user_session(企业账户) 时才成立该跨场景依赖,
    # 从而在探索期把 TESTLAB_DATA_USERNAME/PASSWORD 别名绑定到 BrowserSkill fill。
    "utils.enterprise_user_session": {"dataset": "企业账户", "flow": "token_factory"},
}


@dataclass(frozen=True)
class BrowserAuthSelection:
    dataset_name: str
    row_index: int
    username: str
    private_row: dict[str, str] = field(repr=False)
    source: str = "dataset"
    source_test_id: str = ""
    flow: str = ""
    function_id: str = ""


@dataclass(frozen=True)
class BrowserAuthScene:
    base_url: str = ""
    precondition: str = ""
    function_id: str = ""
    dataset_name: str = ""
    row_index: int | None = None
    sub_function_id: str = ""


def _precondition(config: object) -> str:
    return str(config.get("precondition") or "") if isinstance(config, dict) else ""


def _scene_dataset(fields: object) -> tuple[str, int | None]:
    """Only explicit scene metadata may bind a dataset to a site."""
    configs = [item for item in (fields, (fields or {}).get("data")) if isinstance(item, dict)] if isinstance(fields, dict) else []
    for config in configs:
        for name in ("auth_dataset", "browser_auth_dataset", "login_dataset", "dataset_name"):
            value = str(config.get(name) or "").strip()
            if not value:
                continue
            raw_row = config.get("auth_row", config.get("browser_auth_row", config.get("dataset_row", 0)))
            try:
                row = int(raw_row if raw_row not in (None, "") else 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("场景声明的登录数据集行号无效") from exc
            if not 0 <= row <= 100:
                raise ValueError("场景声明的登录数据集行号超出允许范围")
            return value, row
    return "", None


async def load_browser_auth_scene(context: dict) -> BrowserAuthScene:
    scene_id = str(context.get("sub_function_id") or "").strip()
    try:
        identifier = UUID(scene_id)
    except (ValueError, AttributeError):
        return BrowserAuthScene()

    async with async_session_factory() as db:
        row = (await db.execute(select(
            WebSubFunction.display_name, WebSubFunction.test_data,
            WebSubFunction.custom_config, WebSubFunction.function_id,
            WebFunction.base_url, WebFunction.custom_config,
        ).join(WebFunction, WebFunction.id == WebSubFunction.function_id).where(
            WebSubFunction.id == identifier,
            WebSubFunction.project_id == Project.id,
        ).join(Project, Project.identifier == str(context.get("project_identifier") or "")))).first()
    if row is None:
        raise ValueError("当前 Web 子功能不存在或不属于本项目，拒绝登录")
    dataset_name, row_index = _scene_dataset(row[2])
    if not dataset_name:
        dataset_name, row_index = _scene_dataset(row[1])
    return BrowserAuthScene(
        base_url=row[4] or "",
        precondition=" ".join(filter(None, (
            row[0] or "", _precondition(row[2]), _precondition(row[5]),
            _precondition(row[1]),
        ))),
        function_id=str(row[3]), dataset_name=dataset_name, row_index=row_index,
        sub_function_id=scene_id,
    )


def dataset_rows(dataset: Dataset) -> list[dict]:
    try:
        parsed = json.loads(dataset.content or "")
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"登录数据集「{dataset.name}」不是有效 JSON 对象或行数组") from exc
    rows = parsed if isinstance(parsed, list) else [parsed]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"登录数据集「{dataset.name}」的每一行必须是对象")
    return rows


def _normalized(row: dict, keys: frozenset[str]) -> str:
    values = []
    for key, value in row.items():
        if str(key).strip().lower() not in keys:
            continue
        if not isinstance(value, (str, int)) or not str(value).strip():
            raise ValueError("账号字段必须是有效的非空文本")
        values.append(str(value).strip())
    if not values:
        return ""
    if len(set(values)) != 1:
        raise ValueError("同一组账号字段存在冲突，拒绝自动选择")
    return values[0]


def credential_row(dataset: Dataset, row_index: int) -> BrowserAuthSelection:
    rows = dataset_rows(dataset)
    if not rows:
        raise ValueError(f"登录数据集「{dataset.name}」没有账号行")
    if not 0 <= row_index < len(rows):
        raise ValueError(f"登录数据集「{dataset.name}」不存在第 {row_index} 行")
    private: dict[str, str] = {}
    for key, value in rows[row_index].items():
        if str(key).strip().lower() not in USERNAME_FIELDS | PASSWORD_FIELDS:
            continue
        text = str(value).strip()
        if "\x00" in text or len(text) > 16_384:
            raise ValueError("登录数据包含不支持的凭据字段长度")
        private[str(key)] = text
    username = _normalized(rows[row_index], USERNAME_FIELDS)
    if not _normalized(rows[row_index], PASSWORD_FIELDS) or not username:
        raise ValueError(f"登录数据集「{dataset.name}」缺少账号或密码")
    return BrowserAuthSelection(dataset.name, row_index, username, private)


def _role_tokens(scene: BrowserAuthScene) -> set[str]:
    aliases = {
        "超级管理员": ("超级管理员", "超管"), "平台管理员": ("平台管理员", "admin"),
        "企业管理员": ("企业管理员", "企业", "企业账户"), "管理员": ("管理员",),
        "测试人员": ("测试人员",), "普通用户": ("普通用户",),
    }
    return {
        token.lower() for role, values in aliases.items() if role in scene.precondition
        for token in values
    }


def _valid_accounts(datasets: list[Dataset]) -> list[tuple[Dataset, BrowserAuthSelection]]:
    result = []
    for dataset in datasets:
        if getattr(dataset, "module", "web") != "web":
            continue
        try:
            rows = dataset_rows(dataset)
        except ValueError:
            continue
        for index, row in enumerate(rows):
            try:
                # Do not select raw aliases as if they were actual input values.
                if any(value.startswith("TESTLAB_DATA_") for value in row.values()
                       if isinstance(value, str)):
                    continue
                result.append((dataset, credential_row(dataset, index)))
            except ValueError:
                continue
    return result


def _unique_account(candidates: list[tuple[Dataset, BrowserAuthSelection]]) -> BrowserAuthSelection | None:
    if not candidates:
        return None
    parts = {(item[0].name, item[1].row_index) for item in candidates}
    if len(parts) != 1:
        raise ValueError("当前场景有多个候选账号或账号行，无法唯一确定身份；请指定账号数据集和行号")
    return candidates[0][1]


def _same_origin(left: str, right: str) -> bool:
    if not left or not right:
        return False
    try:
        a, b = urlparse(left), urlparse(right)
        if a.scheme not in ("http", "https") or not a.hostname:
            return False
        return (a.scheme.casefold(), a.hostname, a.port) == (b.scheme.casefold(), b.hostname, b.port)
    except ValueError:
        return False


def _row_role(row: dict) -> str:
    return " ".join(
        str(value).strip().casefold()
        for key, value in row.items()
        if str(key).strip().casefold() in {"role", "role_name", "user_role", "user_type", "角色", "账号角色", "账户类型"}
    )


def matching_account(datasets: list[Dataset], scene: BrowserAuthScene) -> BrowserAuthSelection | None:
    """Match only scene-bound, role-unique or one-dataset-one-row credentials.

    A single account elsewhere in a project must not become an implicit login
    for every site. Multiple candidate rows go to the login-script fallback.
    """
    if scene.dataset_name:
        matches = [item for item in datasets if item.name == scene.dataset_name and item.module == "web"]
        if len(matches) != 1:
            raise ValueError("当前场景绑定的登录数据集不存在或不属于本项目的 Web 模块")
        return credential_row(matches[0], scene.row_index or 0)
    description_matches = []
    if scene.base_url:
        for item in datasets:
            try:
                rows = dataset_rows(item)
            except ValueError:
                continue
            if any(_same_origin(scene.base_url, str(row.get("base_url") or "").strip()) for row in rows):
                description_matches.append(item)
    # Role text does not establish that an account belongs to this site.
    # Without same-origin rows, only the current login script may select data.
    if not description_matches:
        return None
    runtime = [item for item in description_matches if item.name.startswith("运行时/")]
    pool = description_matches
    candidates = _valid_accounts(runtime or pool)
    tokens = _role_tokens(scene)
    if tokens:
        role_matches = []
        for dataset, selection in candidates:
            try:
                role = _row_role(dataset_rows(dataset)[selection.row_index])
            except (IndexError, ValueError):
                continue
            if any(token in role or token in f"{dataset.name} {dataset.description or ''}".casefold()
                   for token in tokens):
                role_matches.append((dataset, selection))
        if len(role_matches) == 1:
            return role_matches[0][1]
    if not description_matches:
        return None
    # Origin evidence alone must not carry an otherwise arbitrary dataset.
    # An explicitly runtime-labelled site collection owns that site's data.
    if not runtime:
        return None
    if len({item[0].name for item in candidates}) == 1 and len(candidates) == 1:
        return candidates[0][1]
    return None


def dataset_references(source: str) -> list[str]:
    """Bounded static extraction; never execute or retain historical secrets."""
    if len(source) > 500_000:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    constants = {
        node.targets[0].id: node.value.value for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }
    references = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "runtime_get":
            continue
        if not node.args:
            continue
        arg = node.args[0]
        name = arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else (
            constants.get(arg.id, "") if isinstance(arg, ast.Name) else ""
        )
        if name and name not in references:
            references.append(name)
    return references


async def _declared_helper_auth(
    project: Project, datasets: list[Dataset], scene: BrowserAuthScene,
) -> tuple[BrowserAuthSelection, str, str] | None:
    """Resolve only the shared helper already imported by this scene's suite."""
    if not scene.sub_function_id:
        return None
    async with async_session_factory() as db:
        scenario = (await db.execute(select(WebTest).where(
            WebTest.project_id == project.id,
            WebTest.sub_function_id == UUID(scene.sub_function_id),
            WebTest.script_language.in_(["python", "pytest"]),
        ).order_by(WebTest.updated_at.desc().nullslast(), WebTest.created_at.desc()).limit(1))).scalars().first()
    if scenario is None or (scene.base_url and not _same_origin(scene.base_url, scenario.base_url)):
        return None
    try:
        source = (await asyncio.to_thread(
            MinIOClient.download_file, scenario.script_path,
        )).decode("utf-8")
    except Exception as error:
        # Attachment cleanup may remove a web attachment while its registered
        # suite remains usable. Read only that exact database-owned suite path;
        # never search arbitrary workspaces or user files for another login.
        from deeptutor.testlab_backend.services.webtest_workspace import webtest_root
        root = webtest_root().resolve()
        candidate = (root / str(scenario.script_path)).resolve()
        if candidate.suffix != ".py" or not candidate.is_file() or candidate.is_symlink() or not candidate.is_relative_to(root):
            raise ValueError("场景正式脚本在附件与工作区均不可读，无法确认共享登录依赖") from error
        try:
            source = await asyncio.to_thread(candidate.read_text, "utf-8")
        except OSError as workspace_error:
            raise ValueError("场景正式脚本在附件与工作区均不可读，无法确认共享登录依赖") from workspace_error
    helpers = sorted(set(re.findall(
        r"from\s+(utils\.[A-Za-z_][A-Za-z0-9_.]*)\s+import\s+", source,
    )) & DECLARED_AUTH_HELPERS.keys())
    if not helpers:
        return None
    if len(helpers) != 1:
        raise ValueError("场景声明了多个共享登录依赖，拒绝猜测账号")
    binding = DECLARED_AUTH_HELPERS[helpers[0]]
    matches = [item for item in datasets if item.name == binding["dataset"] and item.module == "web"]
    if len(matches) != 1:
        raise ValueError(f"场景显式共享登录依赖的数据集不存在或不唯一：{binding['dataset']}")
    return credential_row(matches[0], scene.row_index or 0), str(scenario.id), binding["flow"]


async def _login_scenarios(project: Project, scope) -> list[WebTest]:
    async with async_session_factory() as db:
        statement = select(WebTest).where(
            WebTest.project_id == project.id, WebTest.name.ilike("%登录%"),
            WebTest.script_language.in_(["python", "pytest"]), scope,
        ).order_by(WebTest.updated_at.desc().nullslast(), WebTest.created_at.desc()).limit(8)
        return list((await db.execute(statement)).scalars().all())


async def _login_script_fallback(
    project: Project, datasets: list[Dataset], scene: BrowserAuthScene, function_id: str,
) -> tuple[BrowserAuthSelection, str, str] | None:
    """Reproduce the genuine login helper's choice when current data is absent."""
    del function_id  # The server-resolved scene owns script selection.
    declared = await _declared_helper_auth(project, datasets, scene)
    if declared is not None:
        return declared
    candidates: dict[str, list[tuple[Dataset, BrowserAuthSelection]]] = {}
    for dataset, chosen in _valid_accounts(datasets):
        candidates.setdefault(dataset.name, []).append((dataset, chosen))
    if scene.sub_function_id:
        scenarios = await _login_scenarios(
            project, WebTest.sub_function_id == UUID(scene.sub_function_id),
        )
        if not scenarios:
            # A named sub-scene may not borrow its sibling or parent's login.
            return None
    elif scene.function_id:
        scenarios = await _login_scenarios(project, WebTest.function_id == UUID(scene.function_id))
    else:
        return None
    matches = []
    for scenario in scenarios:
        try:
            source = (await asyncio.to_thread(
                MinIOClient.download_file, scenario.script_path,
            )).decode("utf-8")
        except Exception as error:
            import logging
            logging.getLogger(__name__).warning(
                "登录场景脚本读取失败: scenario=%s error_type=%s",
                scenario.id, type(error).__name__,
            )
            continue
        if ((scene.base_url and not scenario.base_url)
                or (scenario.base_url and not scene.base_url)
                or (scene.base_url and not _same_origin(scene.base_url, scenario.base_url))):
            continue
        names = sorted(set(dataset_references(source)) & set(candidates))
        if len(names) != 1:
            continue
        selection = None
        if len(candidates[names[0]]) == 1:
            selection = candidates[names[0]][0][1]
        row_index = scene.row_index
        row_constants = re.findall(
            r"(?m)^\s*(?:DATASET_ROW|AUTH_ROW|BROWSER_AUTH_ROW)\s*=\s*(\d+)\s*$", source,
        )
        if row_constants:
            if len(set(row_constants)) != 1:
                continue
            row_index = int(row_constants[0])
        if row_index is not None:
            try:
                selection = credential_row(candidates[names[0]][0][0], row_index)
            except ValueError:
                continue
        if selection is None:
            continue
        flow = "token_factory" if TOKEN_FACTORY_HELPERS <= set(re.findall(
            r"\b[A-Za-z_][A-Za-z0-9_]*\b", source,
        )) else ""
        matches.append((selection, str(scenario.id), flow))
    distinct = {(match[0].dataset_name, match[0].row_index, match[2]) for match in matches}
    if len(distinct) != 1:
        return None
    return matches[0]


async def resolve_browser_auth(context: dict, datasets: list | None = None) -> BrowserAuthSelection:
    project_identifier = str(context.get("project_identifier") or "").strip()
    explicit = str(context.get("browser_auth_dataset") or "").strip()
    if not project_identifier:
        raise ValueError("浏览器登录缺少 project_identifier，不能跨项目读取数据集")
    raw_index = context.get("browser_auth_row", 0)
    try:
        row_index = int(raw_index if raw_index not in (None, "") else 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("登录数据集行号必须是整数") from exc
    scene = await load_browser_auth_scene(context) if datasets is None else BrowserAuthScene()
    resources = list(datasets) if datasets is not None else []
    project = None
    if datasets is None:
        async with async_session_factory() as db:
            project = (await db.execute(select(Project).where(
                Project.identifier == project_identifier,
            ))).scalar_one_or_none()
            if project is None:
                raise ValueError("浏览器登录所属项目不存在")
            resources = list((await db.execute(select(Dataset).where(
                Dataset.project_id == project.id, Dataset.module == "web",
            ))).scalars().all())
    if explicit:
        matches = [item for item in resources if item.name == explicit]
        if len(matches) != 1:
            raise ValueError("指定登录账号数据集不存在或不属于当前项目的 Web 模块")
        return credential_row(matches[0], row_index)
    chosen = matching_account(resources, scene)
    if chosen is not None:
        return chosen
    if datasets is None:
        fallback = await _login_script_fallback(
            project, resources, scene, str(context.get("function_id") or ""),
        )
        if fallback is not None:
            selected, script_id, flow = fallback
            return BrowserAuthSelection(
                selected.dataset_name, selected.row_index, selected.username,
                selected.private_row, source="login_scenario", source_test_id=script_id,
                flow=flow,
            )
    raise ValueError("无法从当前项目数据集或登录场景唯一确定账号，请补充账号数据或指定 browser_auth_dataset")


async def apply_browser_auth_context(
    context: dict, datasets: list | None = None, *, required: bool = True,
) -> dict:
    """Resolve the credentials of a named scene, not of ordinary chat.

    General assistants have no scene binding; even visible Chrome may be used
    for a public site. Leave those runs credential-free without reading project
    data. An explicit dataset is always a strict login declaration.
    """
    result = dict(context)
    explicit_dataset = bool(result.get("browser_auth_dataset"))
    has_scene = bool(result.get("sub_function_id"))
    if not required and not (explicit_dataset or has_scene):
        return result
    if not result.get("project_identifier"):
        if required:
            return result
        raise ValueError("指定登录场景时缺少 project_identifier，拒绝读取其他项目的账号数据")
    chosen = await resolve_browser_auth(result, datasets)
    auth_base_url = ""
    if result.get("sub_function_id"):
        auth_base_url = (await load_browser_auth_scene(result)).base_url
    result.update({
        "browser_auth_base_url": auth_base_url,
        "browser_auth_dataset": chosen.dataset_name,
        "browser_auth_row": str(chosen.row_index),
        "browser_auth_username": chosen.username,
        "browser_auth_source": chosen.source,
        "browser_auth_flow": chosen.flow,
        "browser_auth_source_test_id": chosen.source_test_id,
    })
    return result

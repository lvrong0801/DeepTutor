"""
文件夹服务

处理文件夹相关的业务逻辑
"""


from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.repositories.folder_repo import FolderRepository
from deeptutor.testlab_backend.repositories.project_repo import ProjectRepository
from deeptutor.testlab_backend.schemas.folder import FolderCreate, FolderUpdate, FolderMove, FolderInfo, FolderLinks, APIEndpointSummary
from deeptutor.testlab_backend.utils.exceptions import NotFoundException, BadRequestException, ConflictException
from deeptutor.testlab_backend.config.settings import settings


def _validate_web_folder_parent(parent: Folder, folder_type: FolderType) -> None:
    """Web 测试使用两级目录；其他模块保留原有目录深度语义。"""
    if parent.folder_type != folder_type:
        raise BadRequestException("父文件夹与目标文件夹类型必须一致")
    if folder_type == FolderType.WEB_TEST and parent.parent_id is not None:
        raise BadRequestException("Web 测试仅支持二级文件夹，不能继续创建第三级文件夹")


class FolderService:
    """
    文件夹服务类
    
    处理文件夹相关的业务逻辑
    """
    
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = FolderRepository(session)
        self.project_repo = ProjectRepository(session)
    
    async def _get_project_by_identifier(self, identifier: str):
        """获取项目，不存在则抛出异常"""
        project = await self.project_repo.get_by_identifier(identifier)
        if not project:
            raise NotFoundException(resource_type="项目", resource_id=identifier)
        return project

    async def _folder_to_info(self, folder: Folder, project_identifier: str) -> FolderInfo:
        """
        将文件夹模型转换为响应模型

        参考 BrowserStack API 响应格式:
        https://www.browserstack.com/docs/test-management/api-reference/folders

        显示格式: 直接用例数(总用例数)
        """
        data = await self.repo.get_with_counts(folder.id)
# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZaRzlaUkE9PTpiZTIzMzk4Mg==

        # 如果是 API 测试文件夹，查询关联的 API 端点
        api_endpoints = []
        print(f"[FolderService] 处理文件夹: {folder.name}, type: {folder.folder_type}")

        if folder.folder_type == FolderType.API_TEST:
            endpoint_stmt = select(APIEndpoint).where(
                APIEndpoint.folder_id == folder.id
            ).order_by(APIEndpoint.sort_order, APIEndpoint.display_name)

            endpoint_result = await self.session.execute(endpoint_stmt)
            endpoints = endpoint_result.scalars().all()

            print(f"[FolderService] 文件夹 {folder.name} 找到 {len(endpoints)} 个端点")

            # 直接使用数据库中存储的统计数据
            for ep in endpoints:
                print(f"[FolderService] 端点: {ep.display_name}, total_test_cases: {ep.total_test_cases}, total_test_runs: {ep.total_test_runs}")

            api_endpoints = [
                APIEndpointSummary(
                    id=ep.id,
                    display_name=ep.display_name,
                    method=ep.method,
                    path=ep.path,
                    tag_group=ep.tag_group,
                    total_test_cases=ep.total_test_cases or 0,
                    total_test_runs=ep.total_test_runs or 0
                )
                for ep in endpoints
            ]

        # 如果是 WEB 测试文件夹，查询关联的 Web 功能
        web_functions = []
        total_sub_functions = 0  # 累计子功能数
        if folder.folder_type == FolderType.WEB_TEST:
            from sqlalchemy import func as sa_func
            from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
            func_stmt = select(WebFunction).where(
                WebFunction.folder_id == folder.id
            ).order_by(WebFunction.sort_order, WebFunction.display_name)
            func_result = await self.session.execute(func_stmt)
            functions = func_result.scalars().all()

            print(f"[FolderService] 文件夹 {folder.name} 找到 {len(functions)} 个 Web 功能")

            # Match the scenario list's actual folder ownership. Cached counts
            # on parent functions may contain scenes that have since moved out;
            # summing them over both direct and parent records double-counts.
            # A Web root shows itself plus its immediate children. Child folders
            # retain their direct own count; never sum cached WebFunction counters.
            child_ids = (
                await self.session.execute(
                    select(Folder.id).where(
                        Folder.project_id == folder.project_id,
                        Folder.folder_type == FolderType.WEB_TEST,
                        Folder.parent_id == folder.id,
                    )
                )
            ).scalars().all()
            total_sub_functions = (
                await self.session.execute(
                    select(sa_func.count()).select_from(WebSubFunction).where(
                        WebSubFunction.project_id == folder.project_id,
                        WebSubFunction.folder_id.in_([folder.id, *child_ids]),
                    )
                )
            ).scalar_one() or 0

            # 构造 Web 功能简要信息
            web_functions = [
                {
                    "id": str(func.id),
                    "identifier": func.identifier,
                    "display_name": func.display_name,
                    "name": func.name,
                    "description": func.description,
                    "base_url": func.base_url,
                    "business_module": func.business_module,
                    "folder_id": str(func.folder_id) if func.folder_id else None,
                    "total_sub_functions": func.total_sub_functions,
                    "total_test_cases": func.total_test_cases,
                }
                for func in functions
            ]

        # 如果是 API 场景文件夹,统计夹内场景的用例总数(场景行自带聚合,树只需计数徽标)
        if folder.folder_type == FolderType.API_SCENARIO:
            from sqlalchemy import func as sa_func
            from deeptutor.testlab_backend.models.api_case import APICase
            from deeptutor.testlab_backend.models.api_scenario import APIScenario
            case_count_stmt = (
                select(sa_func.count())
                .select_from(APICase)
                .join(APIScenario, APICase.scenario == APIScenario.name)
                .where(
                    APIScenario.folder_id == folder.id,
                    APICase.project_id == folder.project_id,
                )
            )
            total_sub_functions = (
                await self.session.execute(case_count_stmt)
            ).scalar_one() or 0

        # 性能场景文件夹:统计夹内场景数
        if folder.folder_type == FolderType.PERF_SCENARIO:
            from sqlalchemy import func as sa_func
            from deeptutor.testlab_backend.models.perf_test import PerfScenario
            count_stmt = (
                select(sa_func.count())
                .select_from(PerfScenario)
                .where(PerfScenario.folder_id == folder.id)
            )
            total_sub_functions = (
                await self.session.execute(count_stmt)
            ).scalar_one() or 0

        return FolderInfo(
            id=folder.id,
            name=folder.name,
            description=folder.description,
            folder_type=folder.folder_type,
            parent_id=folder.parent_id,
            direct_cases_count=data["direct_cases_count"] if data else 0,
            cases_count=data["cases_count"] if data else 0,
            sub_folders_count=data["sub_folders_count"] if data else 0,
            links=FolderLinks(
                sub_folders=f"{settings.api_prefix}/projects/{project_identifier}/folders/{folder.id}/sub-folders",
            ),
            direct_api_endpoints_count=(
                data["direct_api_endpoints_count"]
                if data and folder.folder_type == FolderType.API_TEST
                else None
            ),
            api_endpoints_count=(
                data["api_endpoints_count"]
                if data and folder.folder_type == FolderType.API_TEST
                else None
            ),
            api_endpoints=api_endpoints,
            web_functions=web_functions if web_functions else None,
            total_sub_functions=(
                total_sub_functions
                if folder.folder_type in (FolderType.WEB_TEST, FolderType.API_SCENARIO, FolderType.PERF_SCENARIO)
                else None
            ),
        )
    
    async def get_folders(
        self,
        project_identifier: str,
        offset: int = 0,
        limit: int = 30,
        folder_type: Optional[str] = None,
    ) -> tuple[list[FolderInfo], int]:
        """获取项目下的所有文件夹列表"""
        project = await self._get_project_by_identifier(project_identifier)

        folders = await self.repo.get_by_project(project.id, offset, limit, folder_type)
        total = await self.repo.count_by_project(project.id, folder_type)

        result = []
        for folder in folders:
            info = await self._folder_to_info(folder, project_identifier)
            result.append(info)

        return result, total

    async def get_root_folders(
        self,
        project_identifier: str,
        offset: int = 0,
        limit: int = 30,
        folder_type: Optional[str] = None,
    ) -> tuple[list[FolderInfo], int]:
        """获取项目下的根文件夹列表（parent_id为null）"""
        project = await self._get_project_by_identifier(project_identifier)

        folders = await self.repo.get_root_folders(project.id, offset, limit, folder_type)

        # 计算根文件夹总数
        from sqlalchemy import func, select
        from deeptutor.testlab_backend.models.folder import Folder as FolderModel
        from deeptutor.testlab_backend.models.folder_type import FolderType

        count_query = select(func.count()).select_from(FolderModel).where(
            FolderModel.project_id == project.id
        ).where(FolderModel.parent_id.is_(None))
# pragma: no cover  MS80OmFIVnBZMlhsa0pYb2phTTZaRzlaUkE9PTpiZTIzMzk4Mg==

        if folder_type:
            count_query = count_query.where(FolderModel.folder_type == FolderType(folder_type))

        count_result = await self.session.execute(count_query)
        total = count_result.scalar_one()

        result = []
        for folder in folders:
            info = await self._folder_to_info(folder, project_identifier)
            result.append(info)

        return result, total

    async def get_folder(
        self,
        project_identifier: str,
        folder_id: UUID,
    ) -> FolderInfo:
        """获取文件夹详情"""
        project = await self._get_project_by_identifier(project_identifier)
        
        folder = await self.repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))
        
        return await self._folder_to_info(folder, project_identifier)
    
    async def get_sub_folders(
        self,
        project_identifier: str,
        folder_id: UUID,
        offset: int = 0,
        limit: int = 30,
        folder_type: Optional[str] = None,
    ) -> tuple[list[FolderInfo], int]:
        """获取子文件夹列表"""
        project = await self._get_project_by_identifier(project_identifier)
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZaRzlaUkE9PTpiZTIzMzk4Mg==

        folder = await self.repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))

        sub_folders = await self.repo.get_sub_folders(folder_id, offset, limit, folder_type)

        result = []
        for sub in sub_folders:
            info = await self._folder_to_info(sub, project_identifier)
            result.append(info)

        # 简化：子文件夹总数
        from sqlalchemy import func, select
        from deeptutor.testlab_backend.models.folder import Folder as FolderModel
        from deeptutor.testlab_backend.models.folder_type import FolderType

        count_query = select(func.count()).select_from(FolderModel).where(
            FolderModel.parent_id == folder_id
        )

        if folder_type:
            count_query = count_query.where(FolderModel.folder_type == FolderType(folder_type))

        count_result = await self.session.execute(count_query)
        total = count_result.scalar_one()

        return result, total
    
    async def create_folder(
        self,
        project_identifier: str,
        data: FolderCreate,
    ) -> FolderInfo:
        """创建文件夹"""
        project = await self._get_project_by_identifier(project_identifier)

        # 验证父文件夹
        if data.parent_id:
            parent = await self.repo.get_by_id(data.parent_id)
            if not parent or parent.project_id != project.id:
                raise BadRequestException("父文件夹不存在或不属于该项目")
            _validate_web_folder_parent(parent, data.folder_type)

        folder = await self.repo.create(
            project_id=project.id,
            parent_id=data.parent_id,
            name=data.name,
            description=data.description,
            folder_type=data.folder_type,
        )

        return await self._folder_to_info(folder, project_identifier)
    
    async def update_folder(
        self,
        project_identifier: str,
        folder_id: UUID,
        data: FolderUpdate,
    ) -> FolderInfo:
        """更新文件夹"""
        project = await self._get_project_by_identifier(project_identifier)
        
        folder = await self.repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))
        
        folder = await self.repo.update(
            folder,
            name=data.name,
            description=data.description,
        )
        
        return await self._folder_to_info(folder, project_identifier)
    
    async def delete_folder(
        self,
        project_identifier: str,
        folder_id: UUID,
    ) -> str:
        """删除文件夹(非空拦截:DB 层是 CASCADE 连坐,删非空文件夹会抹掉全部内容且无回收站)"""
        project = await self._get_project_by_identifier(project_identifier)

        folder = await self.repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))

        blockers = await self._collect_non_empty_blockers(folder_id)
        if blockers:
            detail = "、".join(f"{label} {count} 个" for label, count in blockers)
            raise ConflictException(
                f"文件夹「{folder.name}」不为空({detail}),"
                "请先移出或删除其中的内容再删除文件夹"
            )

        await self.repo.delete(folder)
        return f"文件夹 {folder_id} 已成功删除"

    async def _collect_non_empty_blockers(self, folder_id: UUID) -> list[tuple[str, int]]:
        """统计直接挂在该文件夹下的内容;任一非零即禁止删除。"""
        from sqlalchemy import func
        from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
        from deeptutor.testlab_backend.models.api_scenario import APIScenario
        from deeptutor.testlab_backend.models.api_test import APITest
        from deeptutor.testlab_backend.models.pentest import Pentest
        from deeptutor.testlab_backend.models.perf_test import PerfScenario
        from deeptutor.testlab_backend.models.test_case import TestCase
        from deeptutor.testlab_backend.models.test_scenario import TestScenario
        from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
        from deeptutor.testlab_backend.models.web_test import WebTest

        # (展示名, 模型, 外键列)
        checks: list[tuple[str, type, object]] = [
            ("子文件夹", Folder, Folder.parent_id),
            ("API 场景", APIScenario, APIScenario.folder_id),
            ("性能场景", PerfScenario, PerfScenario.folder_id),
            ("Web 功能", WebFunction, WebFunction.folder_id),
            ("Web 场景", WebSubFunction, WebSubFunction.folder_id),
            ("Web 测试套件", WebTest, WebTest.folder_id),
            ("API 端点", APIEndpoint, APIEndpoint.folder_id),
            ("API 测试", APITest, APITest.folder_id),
            ("APP 测试场景", AndroidTestScenario, AndroidTestScenario.folder_id),
            ("渗透测试", Pentest, Pentest.folder_id),
            ("测试用例", TestCase, TestCase.folder_id),
            ("测试场景", TestScenario, TestScenario.folder_id),
        ]
        blockers: list[tuple[str, int]] = []
        for label, model, column in checks:
            result = await self.session.execute(
                select(func.count()).select_from(model).where(column == folder_id)
            )
            count = result.scalar_one()
            if count:
                blockers.append((label, count))
        return blockers

    async def move_folder(
        self,
        project_identifier: str,
        folder_id: UUID,
        data: FolderMove,
    ) -> FolderInfo:
        """
        移动文件夹到新位置

        参考: https://www.browserstack.com/docs/test-management/api-reference/folders#move-a-folder

        Args:
            project_identifier: 项目标识符
            folder_id: 文件夹 ID
            data: 移动请求数据 (parent_id: 目标父文件夹 ID，为 null 则移动到根目录)

        Returns:
            FolderInfo: 移动后的文件夹信息
        """
        project = await self._get_project_by_identifier(project_identifier)

        folder = await self.repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))

        # 验证目标父文件夹
        if data.parent_id:
            dest = await self.repo.get_by_id(data.parent_id)
            if not dest or dest.project_id != project.id:
                raise BadRequestException("目标父文件夹不存在或不属于该项目")
            _validate_web_folder_parent(dest, folder.folder_type)

            # 检查是否移动到自己
            if data.parent_id == folder_id:
                raise BadRequestException("不能将文件夹移动到自身")

            # 检查是否是子文件夹（防止循环引用）
            current = dest
            while current.parent_id:
                if current.parent_id == folder_id:
                    raise BadRequestException("不能将文件夹移动到其子文件夹中")
                current = await self.repo.get_by_id(current.parent_id)

        folder = await self.repo.move_folder(folder, data.parent_id)
        return await self._folder_to_info(folder, project_identifier)
# pylint: disable  My80OmFIVnBZMlhsa0pYb2phTTZaRzlaUkE9PTpiZTIzMzk4Mg==

    async def copy_folder(
        self,
        project_identifier: str,
        folder_id: UUID,
    ) -> FolderInfo:
        """
        复制文件夹及其所有内容

        Args:
            project_identifier: 项目标识符
            folder_id: 源文件夹 ID

        Returns:
            FolderInfo: 新创建的文件夹信息
        """
        project = await self._get_project_by_identifier(project_identifier)

        folder = await self.repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))

        # 复制文件夹（递归复制）
        new_folder = await self.repo.copy_folder(folder, f"{folder.name} (副本)")

        return await self._folder_to_info(new_folder, project_identifier)


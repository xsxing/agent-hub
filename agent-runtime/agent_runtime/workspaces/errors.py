"""工作区业务错误：每个错误自带 HTTP 状态码与稳定错误码（design D9）。

应用层用一个异常处理器把 :class:`WorkspaceServiceError` 映射为
``{"detail": {"code": ..., "message": ...}}``，避免在每个路由里重复映射。
"""

from __future__ import annotations


class WorkspaceServiceError(Exception):
    """工作区业务错误基类。"""

    status: int = 400
    code: str = "workspace_error"


class WorkspaceNotFound(WorkspaceServiceError):
    """工作区不存在或不属于当前用户（统一 404，不泄漏存在性）。"""

    status = 404
    code = "workspace_not_found"


class WorkspaceNameConflict(WorkspaceServiceError):
    """同名工作区已存在（用户范围内、大小写不敏感）。"""

    status = 400
    code = "workspace_name_conflict"


class WorkspaceNameInvalid(WorkspaceServiceError):
    """工作区名称为空、过长或包含非法字符。"""

    status = 400
    code = "workspace_name_invalid"


class DefaultWorkspaceUndeletable(WorkspaceServiceError):
    """默认工作区不可删除。"""

    status = 409
    code = "default_workspace_undeletable"


class WorkspaceConfirmMismatch(WorkspaceServiceError):
    """删除确认名称与工作区名称不一致。"""

    status = 400
    code = "workspace_confirm_mismatch"


class WorkspaceQuotaExceeded(WorkspaceServiceError):
    """单文件、工作区总大小或文件数超过配额。"""

    status = 413
    code = "workspace_quota_exceeded"


class WorkspacePathInvalid(WorkspaceServiceError):
    """路径非法、越界、目标类型不符或目录非空。"""

    status = 400
    code = "workspace_path_invalid"


class WorkspaceForbidden(WorkspaceServiceError):
    """当前用户是工作区成员，但角色不足以执行该操作。"""

    status = 403
    code = "workspace_forbidden"


class WorkspaceMemberInvalid(WorkspaceServiceError):
    """成员参数非法：角色不支持、用户 id 非法或试图操作所有者。"""

    status = 400
    code = "member_invalid"


class WorkspaceMemberExists(WorkspaceServiceError):
    """目标用户已经是该工作区的成员。"""

    status = 400
    code = "member_exists"


class WorkspaceMemberNotFound(WorkspaceServiceError):
    """成员不存在。"""

    status = 404
    code = "member_not_found"

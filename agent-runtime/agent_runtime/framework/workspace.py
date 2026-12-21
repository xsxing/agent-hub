"""工作区：目录隔离、路径安全、配额，以及本地/sandbox 工作区工具源。

安全边界（对应 design D1 与 specs/agent-workspace/spec.md）：
- 工作区是唯一隔离单元：``<root>/<user_id>/workspaces/<workspace_id>``；同一
  工作区的所有会话共享目录，按需创建并 chmod 0700；
- 所有相对路径在 ``Path.resolve()`` 后必须位于工作区根内，绝对路径、``..``
  与指向根外的符号链接一律拒绝；
- 单文件、单工作区总字节数与文件数都有上限，超限写入在落盘前失败；
- 本模块的 ``WorkspaceToolSource`` 保留本地实现（路径/配额/终端），仅用于单元测试；
- 生产启用工作区工具时，``build_workspace_source`` 返回 ``SandboxToolSource``，
  由 sandbox 服务在工作区隔离容器内执行（无网络、只读根、非 root、资源限制）；
- 默认关闭：只有 ``AGENT_WORKSPACE_TOOLS_ENABLED`` 打开且 agent 显式启用时才暴露工具。
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import stat as stat_module
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePath
from typing import Any

import httpx
from starlette.concurrency import run_in_threadpool

try:  # Linux/POSIX 才有 resource；导入失败时终端资源限制自动降级
    import resource
except ImportError:  # pragma: no cover - 非 POSIX 平台
    resource = None  # type: ignore[assignment]

from .. import mcp_tools
from ..observability import inject_trace_headers, span
from ..prompt_security import wrap_data
from .config import Settings
from .models import Observation, ToolSpec
from .tools import ToolContext

logger = logging.getLogger(__name__)

# Glob/Grep 结果上限（spec：结果有界并提示截断）
RESULT_LIMIT = 100
# 搜索结果中始终忽略的目录（版本控制、依赖、缓存）
IGNORED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
    }
)
# 终端资源限制常量
TERMINAL_MEMORY_LIMIT_BYTES = 512 * 1024 * 1024
TERMINAL_NPROC_LIMIT = 256
TERMINAL_CPU_GRACE_SECONDS = 1
# 终端环境变量白名单（只允许这些键进入子进程）
TERMINAL_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TERM")
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
DEFAULT_LANG = "C.UTF-8"
DEFAULT_TERM = "dumb"
# sandbox 内部 API 接受的工作区工具名（与本地 WorkspaceToolSource 一致）
SANDBOX_TOOL_NAMES = frozenset({"terminal", "file_editor", "glob", "grep"})
# 客户端 HTTP 超时相对终端超时的余量：服务端先超时并返回结果，客户端不要先断开
SANDBOX_TIMEOUT_OVERHEAD_SECONDS = 5


class WorkspaceError(Exception):
    """工作区操作失败（业务错误，工具层应转为 Observation(ok=False)）。"""


class WorkspacePathError(WorkspaceError, ValueError):
    """路径非法或越界。"""


class WorkspaceQuotaError(WorkspaceError, ValueError):
    """文件大小、工作区总量或文件数超过配额。"""


class WorkspaceConfigError(WorkspaceError):
    """工作区工具配置错误：启用但未配置 sandbox，启动/构造时 fail fast。"""


# ---------------------------------------------------------------------------
# 路径与配额辅助
# ---------------------------------------------------------------------------


def _validate_workspace_id(workspace_id: str) -> None:
    """工作区标识只能是单段文件名，避免在路径拼接阶段就产生逃逸。"""
    if not isinstance(workspace_id, str) or not workspace_id:
        raise ValueError("workspace_id 必须是非空字符串")
    if workspace_id in (".", ".."):
        raise ValueError("workspace_id 不能是 . 或 ..")
    if "\x00" in workspace_id:
        raise ValueError("workspace_id 不能包含 NUL 字符")
    if "/" in workspace_id or "\\" in workspace_id or os.sep in workspace_id:
        raise ValueError("workspace_id 不能包含路径分隔符")
    if os.altsep and os.altsep in workspace_id:
        raise ValueError("workspace_id 不能包含路径分隔符")
    if PurePath(workspace_id).is_absolute():
        raise ValueError("workspace_id 不能是绝对路径")


def _validate_relative(relative: str | Path) -> Path:
    """把工具传入的相对路径规范化，并拒绝绝对路径、``..`` 与 NUL。"""
    if isinstance(relative, Path):
        raw = str(relative)
    elif isinstance(relative, str):
        raw = relative
    else:
        raise WorkspacePathError(f"路径必须是字符串，收到 {type(relative).__name__}")
    if "\x00" in raw:
        raise WorkspacePathError("路径不能包含 NUL 字符")
    path = Path(raw) if raw else Path(".")
    if path.is_absolute():
        raise WorkspacePathError(f"不允许绝对路径: {raw}")
    if ".." in path.parts:
        raise WorkspacePathError(f"路径不能包含 ..: {raw}")
    return path


def _validate_pattern(pattern: str, *, tool: str) -> str:
    """校验 Glob/Grep 的模式参数：只能是相对模式，且不含 ``..``。"""
    if not isinstance(pattern, str) or not pattern:
        raise WorkspacePathError(f"{tool} 需要非空 pattern 参数")
    if "\x00" in pattern:
        raise WorkspacePathError("pattern 不能包含 NUL 字符")
    normalized = pattern.replace("\\", "/")
    if normalized.startswith("/") or Path(normalized).is_absolute():
        raise WorkspacePathError(f"{tool} 的 pattern 必须是相对模式: {pattern}")
    if ".." in normalized.split("/"):
        raise WorkspacePathError(f"{tool} 的 pattern 不能包含 ..: {pattern}")
    return pattern


def _match_glob_parts(path_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    """按路径分量匹配 glob，``**`` 可跨任意多级目录。"""
    if not pat_parts:
        return not path_parts
    head = pat_parts[0]
    if head == "**":
        # ** 可以匹配零级或多级目录
        if _match_glob_parts(path_parts, pat_parts[1:]):
            return True
        return bool(path_parts) and _match_glob_parts(path_parts[1:], pat_parts)
    if not path_parts:
        return False
    return fnmatch.fnmatchcase(path_parts[0], head) and _match_glob_parts(
        path_parts[1:], pat_parts[1:]
    )


def _match_glob(relative_path: str, pattern: str) -> bool:
    """匹配相对路径；``*`` 不跨目录，``**`` 跨目录（pathlib 语义）。"""
    path_parts = tuple(part for part in relative_path.split("/") if part not in ("", "."))
    pat_parts = tuple(part for part in pattern.split("/") if part not in ("", "."))
    return _match_glob_parts(path_parts, pat_parts)


def _include_matches(include: str, relative_path: str, name: str) -> bool:
    """Grep 的 include 过滤：既支持文件名模式，也支持相对路径模式。"""
    if fnmatch.fnmatchcase(name, include):
        return True
    return _match_glob(relative_path, include)


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    """按 UTF-8 字节截断文本，返回 ``(文本, 是否截断)``。"""
    limit = max(1, int(limit))
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", errors="replace"), True


def _apply_terminal_limits(settings: Settings) -> list[str]:
    """在子进程内设置资源上限；单项失败只记录并降级，绝不抛出。

    CPU 以终端超时时间为软上限；内存 512 MiB；单文件大小与工作区配额一致；
    进程数 256。返回值是失败项描述，由 preexec 写入 stderr 便于排查。
    """
    if resource is None:  # pragma: no cover - 非 POSIX 平台
        return ["resource 模块不可用"]

    timeout = max(1, int(settings.terminal_timeout))
    file_size = max(1, int(settings.max_file_bytes))
    desired = [
        (
            "CPU",
            getattr(resource, "RLIMIT_CPU", None),
            timeout,
            timeout + TERMINAL_CPU_GRACE_SECONDS,
        ),
        (
            "AS",
            getattr(resource, "RLIMIT_AS", None),
            TERMINAL_MEMORY_LIMIT_BYTES,
            TERMINAL_MEMORY_LIMIT_BYTES,
        ),
        ("FSIZE", getattr(resource, "RLIMIT_FSIZE", None), file_size, file_size),
        (
            "NPROC",
            getattr(resource, "RLIMIT_NPROC", None),
            TERMINAL_NPROC_LIMIT,
            TERMINAL_NPROC_LIMIT,
        ),
    ]
    errors: list[str] = []
    infinity = getattr(resource, "RLIM_INFINITY", -1)
    for label, resource_id, soft, hard in desired:
        if resource_id is None:
            errors.append(f"{label}: 当前平台不支持")
            continue
        try:
            current_soft, current_hard = resource.getrlimit(resource_id)
            new_hard = hard
            if current_hard != infinity:
                new_hard = min(hard, current_hard)
            new_soft = soft
            if new_hard != infinity:
                new_soft = min(new_soft, new_hard)
            if current_soft != infinity:
                new_soft = min(new_soft, current_soft)
            resource.setrlimit(resource_id, (new_soft, new_hard))
        except (OSError, ValueError) as exc:  # 单项失败不拖垮整条命令
            errors.append(f"{label}: {exc}")
    return errors


class Workspace:
    """一个用户工作区的目录：``<root>/<user_id>/workspaces/<workspace_id>``。

    同一工作区的所有会话共享该目录。构造不会创建目录；首次使用工具时调用
    :meth:`ensure` 按需创建。所有文件操作都必须先经过 :meth:`resolve`。
    """

    def __init__(
        self,
        root: str | Path,
        user_id: int,
        workspace_id: str,
        settings: Settings,
    ) -> None:
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 0:
            raise ValueError("user_id 必须是非负整数")
        _validate_workspace_id(workspace_id)
        if not isinstance(settings, Settings):
            raise TypeError("settings 必须是 Settings 实例")
        # abspath 不解析符号链接，保留调用方传入的根路径形态
        self.root = Path(os.path.abspath(os.path.expanduser(str(root))))
        self.user_id = user_id
        self.workspace_id = workspace_id
        self.settings = settings
        self._base_path = self.root / str(user_id) / "workspaces" / workspace_id

    # -- 基本属性 ---------------------------------------------------------

    @property
    def path(self) -> Path:
        """工作区目录名义路径。"""
        return self._base_path

    def _layout_parts(self) -> tuple[str, ...]:
        """相对根目录的路径分段。"""
        return (str(self.user_id), "workspaces", self.workspace_id)

    def ensure(self) -> Path:
        """按需创建工作区目录，并确保各级目录权限为 0700。"""
        root = self.root
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError(f"无法创建工作区根目录 {root}: {exc}") from exc

        root_real = root.resolve(strict=False)
        current = root
        created: list[Path] = []
        for part in self._layout_parts():
            current = current / part
            try:
                if current.is_symlink():
                    raise WorkspacePathError(f"工作区路径不能是符号链接: {current}")
                if current.exists() and not current.is_dir():
                    raise WorkspaceError(f"工作区路径已存在且不是目录: {current}")
                current.mkdir(mode=0o700, exist_ok=True)
                if current.is_symlink():
                    raise WorkspacePathError(f"工作区路径不能是符号链接: {current}")
            except WorkspaceError:
                raise
            except OSError as exc:
                raise WorkspaceError(f"无法创建工作区目录 {current}: {exc}") from exc
            created.append(current)

        try:
            resolved = current.resolve(strict=False)
        except OSError as exc:
            raise WorkspaceError(f"无法解析工作区路径: {exc}") from exc
        if resolved == root_real or not resolved.is_relative_to(root_real):
            raise WorkspacePathError("工作区解析到工作区根之外")

        try:
            for directory in created:
                os.chmod(directory, 0o700)
        except OSError as exc:
            raise WorkspaceError(f"无法设置工作区权限: {exc}") from exc
        return current

    # -- 路径解析 ---------------------------------------------------------

    def _session_base(self) -> Path:
        """返回经校验的工作区真实根目录。

        布局中的每一层都不允许是符号链接；解析结果必须精确等于
        ``root_real/<layout_parts>``，防止根内重定向造成跨工作区访问。
        """
        root_real = self.root.resolve(strict=False)
        current = self.root
        for part in self._layout_parts():
            current = current / part
            try:
                if current.is_symlink():
                    raise WorkspacePathError(f"工作区路径包含符号链接: {current}")
            except OSError as exc:  # 无法判断时按失败处理
                raise WorkspacePathError(f"无法检查工作区路径: {exc}") from exc
        expected = root_real.joinpath(*self._layout_parts())
        try:
            base = self._base_path.resolve(strict=False)
        except OSError as exc:
            raise WorkspacePathError(f"无法解析工作区路径: {exc}") from exc
        if base != expected or base == root_real:
            raise WorkspacePathError("工作区解析到预期目录之外")
        return base

    def resolve(self, relative: str | Path) -> Path:
        """把工作区相对路径解析为真实路径并做越界校验。

        拒绝：绝对路径、任何包含 ``..`` 的路径、解析后不在工作区根内的路径、
        以及指向根外的符号链接（``Path.resolve`` 会展开符号链接）。
        """
        path = _validate_relative(relative)
        base = self._session_base()
        if path == Path("."):
            return base
        try:
            candidate = (base / path).resolve(strict=False)
        except OSError as exc:
            raise WorkspacePathError(f"无法解析路径 {relative}: {exc}") from exc
        if candidate != base and not candidate.is_relative_to(base):
            raise WorkspacePathError(f"路径越界，拒绝访问: {relative}")
        return candidate

    def contains(self, path: str | Path) -> bool:
        """判断任意路径解析后是否位于本工作区内（不抛异常）。"""
        try:
            base = self._session_base()
            candidate = Path(path).resolve(strict=False)
        except OSError, WorkspaceError:
            return False
        return candidate == base or candidate.is_relative_to(base)

    def display(self, path: str | Path) -> str:
        """把工作区内的真实路径转换为方便展示的相对 POSIX 路径。"""
        base = self._session_base()
        try:
            relative = Path(path).resolve(strict=False).relative_to(base)
        except OSError, ValueError:
            raise WorkspacePathError(f"路径不在当前工作区内: {path}") from None
        text = relative.as_posix()
        return text or "."

    # -- 配额 -------------------------------------------------------------

    def usage(self) -> tuple[int, int]:
        """统计工作区已用字节数与普通文件数量（不跟随符号链接）。"""
        base = self._session_base()
        if not base.exists():
            return 0, 0
        total = 0
        count = 0
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            # 配额统计包含 .git 等目录，避免借忽略目录绕过总量限制
            dirnames[:] = [
                name for name in dirnames if not os.path.islink(os.path.join(dirpath, name))
            ]
            for name in filenames:
                full = os.path.join(dirpath, name)
                if os.path.islink(full):
                    continue
                try:
                    info = os.lstat(full)
                except OSError:
                    continue
                if stat_module.S_ISREG(info.st_mode):
                    total += info.st_size
                    count += 1
        return total, count

    def _check_write_quota(self, target: Path, size: int) -> None:
        """在落盘前检查单文件、工作区总量与文件数配额。"""
        max_file = max(1, int(self.settings.max_file_bytes))
        if size > max_file:
            raise WorkspaceQuotaError(f"文件超过单文件上限 {max_file} 字节（本次 {size} 字节）")
        total, count = self.usage()
        existed = target.exists() and target.is_file()
        old_size = target.stat().st_size if existed else 0
        new_total = total - old_size + size
        new_count = count - (1 if existed else 0) + 1
        max_total = max(1, int(self.settings.max_workspace_bytes))
        max_files = max(1, int(self.settings.max_workspace_files))
        if new_total > max_total:
            raise WorkspaceQuotaError(
                f"工作区总大小超过上限 {max_total} 字节（写入后 {new_total} 字节）"
            )
        if new_count > max_files:
            raise WorkspaceQuotaError(
                f"工作区文件数超过上限 {max_files} 个（写入后 {new_count} 个）"
            )

    # -- 文件便捷方法 -----------------------------------------------------

    def read_text(self, relative: str | Path) -> str:
        """读取工作区内 UTF-8 文本文件。"""
        self.ensure()
        target = self.resolve(relative)
        if not target.exists():
            raise WorkspaceError(f"文件不存在: {relative}")
        if not target.is_file():
            raise WorkspaceError(f"不是普通文件: {relative}")
        max_file = max(1, int(self.settings.max_file_bytes))
        size = target.stat().st_size
        if size > max_file:
            raise WorkspaceQuotaError(f"文件超过读取上限 {max_file} 字节（实际 {size} 字节）")
        try:
            return target.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(f"文件不是合法的 UTF-8 文本: {relative}") from exc

    def write_text(self, relative: str | Path, text: str) -> Path:
        """原子写入 UTF-8 文本；任何配额或路径失败都不会改动原文件。"""
        if not isinstance(text, str):
            raise TypeError("写入内容必须是字符串")
        self.ensure()
        target = self.resolve(relative)
        base = self._session_base()
        if target == base:
            raise WorkspaceError("不能写入工作区根目录")
        if target.exists() and target.is_dir():
            raise WorkspaceError(f"目标是目录，不能写入: {relative}")
        data = text.encode("utf-8")
        self._check_write_quota(target, len(data))

        parent = target.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError(f"无法创建父目录: {exc}") from exc
        # 父目录也必须仍在工作区根内（防止并发替换为符号链接）
        if not self.contains(parent):
            raise WorkspacePathError(f"路径越界，拒绝写入: {relative}")

        fd, tmp_name = tempfile.mkstemp(prefix=".workspace-tmp-", dir=str(parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target

    def stat(self, relative: str | Path) -> os.stat_result:
        """返回工作区内路径的 ``os.stat_result``。"""
        self.ensure()
        target = self.resolve(relative)
        if not target.exists():
            raise WorkspaceError(f"文件不存在: {relative}")
        return target.stat()


# ---------------------------------------------------------------------------
# 工具源
# ---------------------------------------------------------------------------


def _scope_matches(workspace: Any, ctx: ToolContext) -> bool:
    """校验工作区对象属于当前请求：所有者与 workspace_id 都必须一致。"""
    return (
        getattr(workspace, "user_id", None) == ctx.user_id
        and getattr(workspace, "workspace_id", None) == ctx.workspace_id
    )


class WorkspaceToolSource:
    """内置工作区工具源：terminal / file_editor / glob / grep。

    所有业务失败都转换为 ``Observation(ok=False, text=可读原因)``；路径、配额、
    超时与命令失败不会以未捕获异常的形式抛给运行时。
    """

    name = "workspace"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # -- ToolSource 协议 --------------------------------------------------

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        """返回 4 个工作区工具定义（顺序稳定）。"""
        return [
            ToolSpec(
                name="terminal",
                description=(
                    "在工作区目录内执行 bash 命令。环境变量已白名单化，"
                    "命令有超时、输出截断与资源限制；不具备网络隔离。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "description": "要执行的 bash 命令，工作目录固定为工作区",
                        }
                    },
                    "required": ["command"],
                    "additionalProperties": False,
                },
                source=self.name,
                destructive=True,
            ),
            ToolSpec(
                name="file_editor",
                description=(
                    "查看、创建、替换或插入工作区内的 UTF-8 文本文件。"
                    "路径必须位于工作区内，写入受大小与文件数配额限制。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "enum": ["view", "create", "str_replace", "insert"],
                            "description": "view 查看；create 创建或覆盖；"
                            "str_replace 替换唯一片段；insert 在指定行位置插入",
                        },
                        "path": {
                            "type": "string",
                            "description": "工作区内相对路径",
                        },
                        "file_text": {
                            "type": "string",
                            "description": "create 时的完整文件内容",
                        },
                        "old_str": {
                            "type": "string",
                            "description": "str_replace 时要被替换的片段（必须唯一）",
                        },
                        "new_str": {
                            "type": "string",
                            "description": "str_replace 的替换文本；insert 的插入文本",
                        },
                        "insert_line": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "insert 的插入位置：0 表示文件开头，N 表示第 N 行之后",
                        },
                    },
                    "required": ["command", "path"],
                    "additionalProperties": False,
                },
                source=self.name,
                destructive=True,
            ),
            ToolSpec(
                name="glob",
                description=(
                    "在工作区内按 glob 模式查找文件，自动忽略 .git、"
                    "node_modules、__pycache__、.venv 等目录，最多返回 100 条。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "相对 glob 模式，如 **/*.py 或 *.txt",
                        },
                        "path": {
                            "type": "string",
                            "description": "搜索起始目录（工作区内相对路径，默认 .）",
                            "default": ".",
                        },
                    },
                    "required": ["pattern"],
                    "additionalProperties": False,
                },
                source=self.name,
            ),
            ToolSpec(
                name="grep",
                description=(
                    "在工作区内按正则表达式搜索文本文件，跳过二进制与超限文件，"
                    "自动忽略依赖/缓存目录，最多返回 100 条 path:line:content。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "Python 正则表达式",
                        },
                        "path": {
                            "type": "string",
                            "description": "搜索起始路径（工作区内相对路径，默认 .）",
                            "default": ".",
                        },
                        "include": {
                            "type": "string",
                            "description": "可选文件过滤，如 *.py 或 src/*.py",
                        },
                    },
                    "required": ["pattern"],
                    "additionalProperties": False,
                },
                source=self.name,
            ),
        ]

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        """分派并执行工具；同步文件/子进程操作放到线程池，所有可预期错误转为错误观察。"""
        workspace = getattr(ctx, "workspace", None)
        if workspace is None:
            return Observation(ok=False, text="工作区工具不可用：当前请求未配置工作区")
        if not isinstance(arguments, dict):
            return Observation(ok=False, text="工具参数必须是 JSON 对象")
        # 防止把 A 工作区的工作区对象误用于 B 工作区
        if not _scope_matches(workspace, ctx):
            return Observation(ok=False, text="工作区与请求不匹配，已拒绝执行")

        handlers = {
            "terminal": self._terminal,
            "file_editor": self._file_editor,
            "glob": self._glob,
            "grep": self._grep,
        }
        handler = handlers.get(spec.name)
        if handler is None:
            return Observation(ok=False, text=f"未知的工作区工具: {spec.name}")

        try:
            await run_in_threadpool(workspace.ensure)
            return await run_in_threadpool(handler, workspace, arguments)
        except WorkspacePathError as exc:
            return Observation(ok=False, text=f"路径不安全，已拒绝: {exc}")
        except WorkspaceQuotaError as exc:
            return Observation(ok=False, text=f"工作区配额超限: {exc}")
        except WorkspaceError as exc:
            return Observation(ok=False, text=str(exc))
        except subprocess.TimeoutExpired as exc:  # 兜底，正常应在 handler 内处理
            return Observation(ok=False, text=f"[timeout] 命令执行超时: {exc}")
        except (OSError, ValueError, UnicodeError) as exc:
            return Observation(ok=False, text=f"工具执行失败: {exc}")
        except Exception as exc:  # noqa: BLE001 - 工具边界不允许把异常抛给运行时
            logger.exception("工作区工具执行异常: %s", spec.name)
            return Observation(ok=False, text=f"工具执行异常: {exc}")

    # -- terminal ---------------------------------------------------------

    def _terminal(self, workspace: Workspace, arguments: dict[str, Any]) -> Observation:
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return Observation(ok=False, text="terminal 需要非空 command 参数")

        settings = workspace.settings
        timeout = max(1, int(settings.terminal_timeout))
        output_limit = max(1, int(settings.terminal_output_limit))
        env = self._terminal_env(workspace)

        def preexec() -> None:  # pragma: no cover - 在 fork 后的子进程执行
            errors = _apply_terminal_limits(settings)
            if errors:
                try:
                    os.write(
                        2,
                        ("[workspace] 终端资源限制降级: " + "; ".join(errors) + "\n").encode(
                            "utf-8", errors="replace"
                        ),
                    )
                except OSError:
                    pass

        posix = os.name == "posix"
        try:
            process = subprocess.Popen(
                ["/bin/bash", "-lc", command],
                cwd=str(workspace.path),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=posix,
                preexec_fn=preexec if posix and resource is not None else None,
            )
        except OSError as exc:
            return Observation(
                ok=False,
                text=f"无法启动终端命令: {exc}",
                data={"command": command, "exit_code": None, "truncated": False},
            )

        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            # 杀掉整个进程组，避免 bash 的子进程继续运行或占住管道
            self._kill_process_group(process)
            try:
                stdout, stderr = process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""

        body = stdout or ""
        if stderr:
            body += ("[stderr]\n" if body and not body.endswith("\n") else "") + stderr
        body, truncated = _truncate_text(body, output_limit)

        exit_code = process.returncode
        if timed_out:
            header = f"[timeout] 命令执行超时（超过 {timeout} 秒），已终止。"
            ok = False
        else:
            header = f"exit code: {exit_code}"
            ok = exit_code == 0
        text = header
        if body:
            text += "\n" + body
        if truncated:
            text += f"\n[truncated] 输出超过 {output_limit} 字节，已截断"
        # 命令输出是不可信数据：保留 exit code/超时/截断标记，但整体封装。
        return Observation(
            ok=ok,
            text=wrap_data(text, source="terminal", trust="untrusted"),
            data={
                "command": command,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "truncated": truncated,
            },
            source="terminal",
            trust="untrusted",
        )

    @staticmethod
    def _terminal_env(workspace: Workspace) -> dict[str, str]:
        """构造终端环境白名单，绝不继承宿主机令牌/数据库 URL 等变量。"""
        source = os.environ
        env = {
            "PATH": source.get("PATH") or DEFAULT_PATH,
            "HOME": str(workspace.path),
            "LANG": source.get("LANG") or DEFAULT_LANG,
            "LC_ALL": source.get("LC_ALL") or DEFAULT_LANG,
            "TERM": source.get("TERM") or DEFAULT_TERM,
        }
        # 只保留白名单键；显式清空其余宿主机环境
        return {key: env[key] for key in TERMINAL_ENV_KEYS}

    @staticmethod
    def _kill_process_group(process: subprocess.Popen) -> None:
        """尽力终止整个会话进程组，失败时退回终止单个进程。"""
        try:
            os.killpg(os.getpgid(process.pid), 9)
        except OSError, ProcessLookupError:
            try:
                process.kill()
            except OSError:
                pass

    # -- file_editor ------------------------------------------------------

    def _file_editor(self, workspace: Workspace, arguments: dict[str, Any]) -> Observation:
        command = arguments.get("command")
        if command not in ("view", "create", "str_replace", "insert"):
            return Observation(
                ok=False,
                text="file_editor 的 command 必须是 view/create/str_replace/insert",
            )
        path = arguments.get("path")
        if not isinstance(path, str) or not path:
            return Observation(ok=False, text="file_editor 需要非空 path 参数")

        if command == "view":
            content = workspace.read_text(path)
            relative = workspace.display(workspace.resolve(path))
            return Observation(
                ok=True,
                text=wrap_data(
                    f"{relative}\n{content}",
                    source="file_editor",
                    trust="untrusted",
                    attrs={"path": relative},
                ),
                data={"path": relative, "content": content},
                source="file_editor",
                trust="untrusted",
            )

        if command == "create":
            file_text = arguments.get("file_text", "")
            if not isinstance(file_text, str):
                return Observation(ok=False, text="create 的 file_text 必须是字符串")
            target = workspace.write_text(path, file_text)
            relative = workspace.display(target)
            size = len(file_text.encode("utf-8"))
            # 系统生成的写操作确认保持可信，不封装为不可信数据。
            return Observation(
                ok=True,
                text=f"已写入 {relative}（{size} 字节）",
                data={"path": relative, "bytes": size},
                source="file_editor",
                trust="trusted",
            )

        if command == "str_replace":
            old_str = arguments.get("old_str")
            new_str = arguments.get("new_str")
            if not isinstance(old_str, str) or not old_str:
                return Observation(ok=False, text="str_replace 需要非空 old_str 参数")
            if not isinstance(new_str, str):
                return Observation(ok=False, text="str_replace 需要 new_str 参数")
            content = workspace.read_text(path)
            occurrences = content.count(old_str)
            if occurrences == 0:
                return Observation(ok=False, text=f"未找到要替换的片段: {old_str!r}")
            if occurrences > 1:
                return Observation(
                    ok=False,
                    text=f"片段出现 {occurrences} 次，无法唯一替换，请提供更长上下文",
                )
            updated = content.replace(old_str, new_str, 1)
            target = workspace.write_text(path, updated)
            relative = workspace.display(target)
            size = len(updated.encode("utf-8"))
            return Observation(
                ok=True,
                text=f"已替换 {relative} 中的片段（写入后 {size} 字节）",
                data={"path": relative, "bytes": size},
                source="file_editor",
                trust="trusted",
            )

        # insert
        insert_line = arguments.get("insert_line")
        if isinstance(insert_line, bool) or not isinstance(insert_line, int):
            return Observation(ok=False, text="insert 需要整数 insert_line 参数")
        new_str = arguments.get("new_str")
        if not isinstance(new_str, str):
            return Observation(ok=False, text="insert 需要 new_str 参数")
        content = workspace.read_text(path)
        lines = content.splitlines(keepends=True)
        if insert_line < 0 or insert_line > len(lines):
            return Observation(
                ok=False,
                text=f"insert_line 必须在 0..{len(lines)} 之间，收到 {insert_line}",
            )
        if insert_line == 0:
            updated = new_str + content
        else:
            prefix = "".join(lines[:insert_line])
            if prefix and not prefix.endswith("\n"):
                prefix += "\n"
            rest = "".join(lines[insert_line:])
            if rest and not new_str.endswith("\n"):
                new_str += "\n"
            updated = prefix + new_str + rest
        target = workspace.write_text(path, updated)
        relative = workspace.display(target)
        size = len(updated.encode("utf-8"))
        return Observation(
            ok=True,
            text=f"已在 {relative} 第 {insert_line} 行后插入内容（写入后 {size} 字节）",
            data={"path": relative, "bytes": size},
            source="file_editor",
            trust="trusted",
        )

    # -- glob -------------------------------------------------------------

    def _glob(self, workspace: Workspace, arguments: dict[str, Any]) -> Observation:
        pattern = arguments.get("pattern")
        if not isinstance(pattern, str):
            return Observation(ok=False, text="glob 的 pattern 必须是字符串")
        pattern = _validate_pattern(pattern, tool="glob")
        start = arguments.get("path", ".")
        if start is None:
            start = "."
        if not isinstance(start, str):
            return Observation(ok=False, text="glob 的 path 必须是字符串")
        base = workspace.resolve(start)
        if not base.exists():
            return Observation(ok=False, text=f"路径不存在: {start}")
        if self._is_ignored_base(workspace, base):
            return Observation(
                ok=True,
                text=wrap_data("路径位于被忽略目录，未执行搜索", source="glob", trust="untrusted"),
                source="glob",
                trust="untrusted",
            )

        matches: list[str] = []
        truncated = False
        for full in self._iter_files(workspace, base, pattern):
            matches.append(workspace.display(full))
            if len(matches) > RESULT_LIMIT:
                truncated = True
                break

        lines = sorted(set(matches[:RESULT_LIMIT]))
        if not lines:
            return Observation(
                ok=True,
                text=wrap_data("未找到匹配项", source="glob", trust="untrusted"),
                data={"matches": []},
                source="glob",
                trust="untrusted",
            )
        text = "\n".join(lines)
        if truncated:
            text += f"\n[truncated] 结果超过 {RESULT_LIMIT} 条，已截断"
        return Observation(
            ok=True,
            text=wrap_data(text, source="glob", trust="untrusted"),
            data={"matches": lines, "truncated": truncated},
            source="glob",
            trust="untrusted",
        )

    # -- grep -------------------------------------------------------------

    def _grep(self, workspace: Workspace, arguments: dict[str, Any]) -> Observation:
        raw_pattern = arguments.get("pattern")
        if not isinstance(raw_pattern, str):
            return Observation(ok=False, text="grep 需要字符串 pattern 参数")
        try:
            regex = re.compile(raw_pattern)
        except re.error as exc:
            return Observation(ok=False, text=f"正则表达式非法: {exc}")

        start = arguments.get("path", ".")
        if start is None:
            start = "."
        if not isinstance(start, str):
            return Observation(ok=False, text="grep 的 path 必须是字符串")
        include = arguments.get("include")
        if include is not None:
            include = _validate_pattern(include, tool="grep include")
        base = workspace.resolve(start)
        if not base.exists():
            return Observation(ok=False, text=f"路径不存在: {start}")
        if self._is_ignored_base(workspace, base):
            return Observation(
                ok=True,
                text=wrap_data("路径位于被忽略目录，未执行搜索", source="grep", trust="untrusted"),
                source="grep",
                trust="untrusted",
            )

        max_file = max(1, int(workspace.settings.max_file_bytes))
        matches: list[str] = []
        truncated = False
        for full in self._iter_files(workspace, base, None):
            if include is not None:
                relative_base = self._relative_to_base(base, full)
                if not _include_matches(include, relative_base, full.name):
                    continue
            try:
                size = full.stat().st_size
                if size > max_file:
                    continue
                data = full.read_bytes()
            except OSError:
                continue
            if b"\x00" in data:  # 跳过二进制文件
                continue
            text = data.decode("utf-8", errors="replace")
            relative = workspace.display(full)
            for line_number, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    matches.append(f"{relative}:{line_number}:{line}")
                    if len(matches) > RESULT_LIMIT:
                        truncated = True
                        break
            if truncated:
                break

        if not matches:
            return Observation(
                ok=True,
                text=wrap_data("未找到匹配项", source="grep", trust="untrusted"),
                data={"matches": []},
                source="grep",
                trust="untrusted",
            )
        lines = matches[:RESULT_LIMIT]
        text = "\n".join(lines)
        if truncated:
            text += f"\n[truncated] 结果超过 {RESULT_LIMIT} 条，已截断"
        return Observation(
            ok=True,
            text=wrap_data(text, source="grep", trust="untrusted"),
            data={"matches": lines, "truncated": truncated},
            source="grep",
            trust="untrusted",
        )

    # -- 遍历辅助 ---------------------------------------------------------

    def _iter_files(self, workspace: Workspace, base: Path, pattern: str | None) -> Iterator[Path]:
        """遍历工作区内普通文件；跳过忽略目录、符号链接与根外路径。

        ``pattern`` 为 None 表示不过滤（Grep），否则用 glob 匹配相对 base 的路径。
        """
        if base.is_file():
            if pattern is None or _match_glob(base.name, pattern):
                if workspace.contains(base) and not base.is_symlink():
                    yield base
            return

        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = [
                name
                for name in dirnames
                if name not in IGNORED_DIRS and not os.path.islink(os.path.join(dirpath, name))
            ]
            for name in filenames:
                full = Path(dirpath) / name
                if name in IGNORED_DIRS or full.is_symlink():
                    continue
                if not workspace.contains(full):
                    continue
                if pattern is not None:
                    relative = self._relative_to_base(base, full)
                    if not _match_glob(relative, pattern):
                        continue
                yield full

    @staticmethod
    def _relative_to_base(base: Path, path: Path) -> str:
        try:
            return path.relative_to(base).as_posix()
        except ValueError:
            return path.name

    @staticmethod
    def _is_ignored_base(workspace: Workspace, base: Path) -> bool:
        """起始路径本身落在被忽略目录中时，直接报告不搜索。"""
        try:
            relative = base.relative_to(workspace.resolve("."))
        except ValueError, WorkspaceError:
            return True
        return any(part in IGNORED_DIRS for part in relative.parts)


class SandboxToolSource:
    """通过 sandbox 内部 HTTP API 执行工作区工具。

    对外暴露与 :class:`WorkspaceToolSource` 相同的四个工具、描述与参数，但
    执行统一转发到 ``POST {AGENT_WORKSPACE_SANDBOX_URL}/v1/tools/<tool>``，
    由该工作区的隔离容器处理。所有传输/HTTP/超时错误都转为
    ``Observation(ok=False)``，不会把异常抛给 agent 循环；错误文本与日志不
    包含内部令牌、命令文本或文件内容。
    """

    name = "workspace"

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        base_url = (settings.workspace_sandbox_url or "").strip().rstrip("/")
        if not base_url:
            raise WorkspaceConfigError(
                "工作区工具已启用，但未配置 AGENT_WORKSPACE_SANDBOX_URL；拒绝回退到进程内执行"
            )
        self.settings = settings
        self.base_url = base_url
        self._token = settings.workspace_sandbox_token
        # 可注入共享客户端；默认每次调用创建 trust_env=False 的临时客户端，
        # 避免 sandbox 内部地址被开发者/系统 HTTP(S)_PROXY 转发。
        self._client = client
        terminal_timeout = max(1, int(settings.terminal_timeout))
        configured = max(1, int(settings.workspace_sandbox_timeout))
        # 客户端必须比服务端终端超时更晚超时，才能拿到 timeout 结果而不是
        # 在服务端仍在终止进程时提前断开连接。
        self.timeout = max(configured, terminal_timeout + SANDBOX_TIMEOUT_OVERHEAD_SECONDS)

    # -- ToolSource 协议 --------------------------------------------------

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        """返回与本地实现完全一致的 4 个工具定义（描述、参数、顺序不变）。"""
        return await WorkspaceToolSource(self.settings).list_specs(ctx)

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        """把一次工具调用异步转发给 sandbox；所有可预期错误都转为错误观察。"""
        if spec.name not in SANDBOX_TOOL_NAMES:
            return Observation(ok=False, text=f"未知的工作区工具: {spec.name}")
        if not isinstance(arguments, dict):
            return Observation(ok=False, text="工具参数必须是 JSON 对象")
        workspace = getattr(ctx, "workspace", None)
        if workspace is None:
            return Observation(ok=False, text="工作区工具不可用：当前请求未配置工作区")
        # 防止把 A 工作区的工作区对象误用于 B 工作区
        if not _scope_matches(workspace, ctx):
            return Observation(ok=False, text="工作区与请求不匹配，已拒绝执行")

        try:
            # 工作区目录必须先存在：sandbox 的 volume-subpath 要求子目录已创建
            await run_in_threadpool(workspace.ensure)
        except WorkspaceError as exc:
            return Observation(ok=False, text=str(exc))
        except (OSError, ValueError) as exc:
            return Observation(ok=False, text=f"工作区准备失败: {exc}")

        payload = {
            "user_id": ctx.user_id,
            "session_id": ctx.session_id,
            # sandbox 按 (user_id, workspace_id) 复用容器并只挂载该工作区目录。
            "workspace_id": ctx.workspace_id,
            "arguments": arguments,
        }
        try:
            observation = await self._post(spec.name, payload)
        except Exception as exc:  # noqa: BLE001 - 工具边界不允许把异常抛给运行时
            logger.warning(
                "sandbox 工作区工具调用失败: tool=%s error=%s",
                spec.name,
                type(exc).__name__,
            )
            return Observation(ok=False, text=f"sandbox 工具执行失败: {type(exc).__name__}")
        return self._apply_result_boundary(spec.name, arguments, observation)

    @staticmethod
    def _apply_result_boundary(
        tool: str, arguments: dict[str, Any], observation: Observation
    ) -> Observation:
        """按工具与 ``file_editor`` 命令标记 sandbox 返回结果的来源与信任。

        - terminal / file_editor view / glob / grep：不可信数据块；
        - file_editor create/str_replace/insert：系统生成的确认，保持可信且不封装；
        - 错误结果：保留 sandbox 原始文本与 data，不封装。
        """
        if not observation.ok:
            return observation

        if tool == "file_editor":
            command = arguments.get("command")
            if command == "view":
                path = arguments.get("path")
                attrs = {"path": path} if isinstance(path, str) and path else None
                return observation.model_copy(
                    update={
                        "text": wrap_data(
                            observation.text,
                            source="file_editor",
                            trust="untrusted",
                            attrs=attrs,
                        ),
                        "source": "file_editor",
                        "trust": "untrusted",
                    }
                )
            if command in ("create", "str_replace", "insert"):
                return observation.model_copy(update={"source": "file_editor", "trust": "trusted"})
            return observation

        if tool in ("terminal", "glob", "grep"):
            return observation.model_copy(
                update={
                    "text": wrap_data(observation.text, source=tool, trust="untrusted"),
                    "source": tool,
                    "trust": "untrusted",
                }
            )
        return observation

    # -- HTTP -------------------------------------------------------------

    async def _post(self, tool: str, payload: dict[str, Any]) -> Observation:
        """POST 到 sandbox 内部 API，并把结果映射为 Observation。"""
        try:
            json.dumps(payload, ensure_ascii=False)
        except TypeError, ValueError:
            return Observation(ok=False, text="工具参数无法序列化为 JSON")
        path = f"/v1/tools/{tool}"
        base_headers = {
            "Content-Type": "application/json",
            "X-Sandbox-Token": self._token,
        }

        with span(
            "sandbox.request",
            method="POST",
            path=path,
            tool=tool,
        ) as request_span:
            headers = inject_trace_headers(dict(base_headers))
            async with mcp_tools.http_client_scope(
                self._client, timeout=self.timeout, trust_env=False
            ) as client:
                try:
                    response = await client.post(
                        f"{self.base_url}{path}",
                        json=payload,
                        headers=headers,
                        timeout=self.timeout,
                    )
                except httpx.TimeoutException:
                    return Observation(ok=False, text="sandbox 服务响应超时，请稍后重试")
                except httpx.RequestError as exc:
                    return Observation(
                        ok=False,
                        text=f"sandbox 服务不可达: {type(exc).__name__}",
                    )
                except (OSError, ValueError) as exc:
                    return Observation(ok=False, text=f"sandbox 请求失败: {type(exc).__name__}")

            status_code = response.status_code
            request_span.set_attribute("status_code", status_code)
            if status_code == 401:
                return Observation(
                    ok=False,
                    text="sandbox 服务认证失败（HTTP 401）：内部令牌无效或未配置",
                )
            if not 200 <= status_code < 300:
                return Observation(
                    ok=False,
                    text=self._http_error_text(status_code, response.content),
                )

            try:
                result = response.json()
            except ValueError:
                return Observation(ok=False, text="sandbox 响应不是合法 JSON")
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("ok"), bool)
                or not isinstance(result.get("text"), str)
            ):
                return Observation(ok=False, text="sandbox 响应格式异常")
            return Observation(ok=result["ok"], text=result["text"], data=result.get("data"))

    @staticmethod
    def _http_error_text(status: int, raw: bytes) -> str:
        """把 HTTP 错误转成可读文本；401 已在外层单独处理，避免泄漏细节。"""
        detail = ""
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                candidate = parsed.get("text") or parsed.get("message")
                if not candidate:
                    inner = parsed.get("detail")
                    if isinstance(inner, dict):
                        candidate = inner.get("message") or inner.get("code")
                if isinstance(candidate, str):
                    detail = " ".join(candidate.split())[:300]
        except Exception:  # noqa: BLE001 - 错误响应不可解析时只返回状态码
            detail = ""
        suffix = f": {detail}" if detail else ""
        return f"sandbox 服务返回异常状态（HTTP {status}）{suffix}"


def build_workspace_source(
    settings: Settings, enabled: bool
) -> WorkspaceToolSource | SandboxToolSource | None:
    """按双重开关构造工作区工具源；默认（任一为假）返回 None。

    ``settings.workspace_tools_enabled`` 是部署级开关（环境变量
    ``AGENT_WORKSPACE_TOOLS_ENABLED``）；``enabled`` 是 agent preset 的显式
    开关。只有两者同时为真时才向模型暴露工具。

    启用后必须配置 ``AGENT_WORKSPACE_SANDBOX_URL``：返回 ``SandboxToolSource``；
    缺少配置时抛 :class:`WorkspaceConfigError` fail fast，禁止静默回退到
    进程内 :class:`WorkspaceToolSource`。
    """
    if not (settings.workspace_tools_enabled and enabled):
        return None
    if not (settings.workspace_sandbox_url or "").strip():
        raise WorkspaceConfigError(
            "工作区工具已启用，但未配置 AGENT_WORKSPACE_SANDBOX_URL；拒绝回退到进程内执行"
        )
    return SandboxToolSource(settings)


__all__ = [
    "IGNORED_DIRS",
    "RESULT_LIMIT",
    "SANDBOX_TOOL_NAMES",
    "SandboxToolSource",
    "WorkspaceConfigError",
    "Workspace",
    "WorkspaceError",
    "WorkspacePathError",
    "WorkspaceQuotaError",
    "WorkspaceToolSource",
    "build_workspace_source",
]

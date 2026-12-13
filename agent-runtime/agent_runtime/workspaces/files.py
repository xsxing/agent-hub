"""工作区文件系统：路径布局、路径安全、配额统计与文件操作辅助。

新布局（design D1）::

    <root>/<user_id>/workspaces/<workspace_id>/

安全规则与 ``framework.workspace`` 一致：所有相对路径先拒绝绝对路径、``..``
与 NUL，再把 ``Path.resolve()`` 的结果限制在工作区根内，因此指向根外的符号
链接同样被拒绝。本模块只做文件系统操作；所有权校验由调用方（服务层）完成。
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import stat as stat_module
import tempfile
from pathlib import Path, PurePath
from typing import Any

from ..framework.workspace import WorkspacePathError, _validate_relative
from .errors import WorkspacePathInvalid, WorkspaceQuotaExceeded

WORKSPACES_DIRNAME = "workspaces"
# 粘贴附件目录：按会话隔离，路径为 ``pasted/<session_id>/<file>``。
PASTED_DIRNAME = "pasted"
# 目录列表上限：超过时返回前 limit 项并标记 truncated（design D4）。
DEFAULT_LIST_LIMIT = 500
# 上传流式读取的块大小：不把整个文件读进内存。
UPLOAD_CHUNK_BYTES = 1024 * 1024
# 上传/写入过程中的临时文件不计入配额（它们在最终落盘前存在）。
TEMP_FILE_PREFIXES = (".workspace-upload-", ".workspace-tmp-")


def validate_user_id(user_id: int) -> int:
    """用户标识必须是非负整数；bool 是 int 的子类，需要单独排除。"""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 0:
        raise WorkspacePathInvalid("user_id 必须是非负整数")
    return user_id


def validate_workspace_id(workspace_id: str) -> str:
    """工作区标识只能是单段目录名，避免在路径拼接阶段产生逃逸。"""
    if not isinstance(workspace_id, str) or not workspace_id:
        raise WorkspacePathInvalid("workspace_id 必须是非空字符串")
    if workspace_id in (".", ".."):
        raise WorkspacePathInvalid("workspace_id 不能是 . 或 ..")
    if "\x00" in workspace_id:
        raise WorkspacePathInvalid("workspace_id 不能包含 NUL 字符")
    if "/" in workspace_id or "\\" in workspace_id or os.sep in workspace_id:
        raise WorkspacePathInvalid("workspace_id 不能包含路径分隔符")
    if os.altsep and os.altsep in workspace_id:
        raise WorkspacePathInvalid("workspace_id 不能包含路径分隔符")
    if PurePath(workspace_id).is_absolute():
        raise WorkspacePathInvalid("workspace_id 不能是绝对路径")
    return workspace_id


def validate_filename(name: str) -> str:
    """上传文件名只能是单段名称：拒绝分隔符、``.``/``..`` 与 NUL。"""
    if not isinstance(name, str) or not name or name in (".", ".."):
        raise WorkspacePathInvalid("文件名不合法")
    if "\x00" in name:
        raise WorkspacePathInvalid("文件名不能包含 NUL 字符")
    if "/" in name or "\\" in name or os.sep in name:
        raise WorkspacePathInvalid(f"文件名不能包含路径分隔符: {name}")
    if os.altsep and os.altsep in name:
        raise WorkspacePathInvalid(f"文件名不能包含路径分隔符: {name}")
    if PurePath(name).is_absolute():
        raise WorkspacePathInvalid(f"文件名必须是相对名称: {name}")
    return name


def workspace_root(root: str | Path) -> Path:
    """工作区根目录（不解析符号链接，保留调用方传入形态）。"""
    return Path(os.path.abspath(os.path.expanduser(str(root))))


def workspace_path(root: str | Path, user_id: int, workspace_id: str) -> Path:
    """工作区名义路径：``<root>/<user_id>/workspaces/<workspace_id>``。"""
    validate_user_id(user_id)
    validate_workspace_id(workspace_id)
    return workspace_root(root) / str(user_id) / WORKSPACES_DIRNAME / workspace_id


def _check_not_symlink(path: Path) -> None:
    try:
        if path.is_symlink():
            raise WorkspacePathInvalid(f"工作区路径不能是符号链接: {path}")
    except OSError as exc:  # 无法判断时按失败处理
        raise WorkspacePathInvalid(f"无法检查工作区路径: {exc}") from exc


def ensure_workspace_dir(root: str | Path, user_id: int, workspace_id: str) -> Path:
    """按需创建 ``<root>/<user_id>/workspaces/<workspace_id>`` 并设为 0700。"""
    base_root = workspace_root(root)
    base = workspace_path(base_root, user_id, workspace_id)
    try:
        base_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WorkspacePathInvalid(f"无法创建工作区根目录: {exc}") from exc

    user_dir = base_root / str(user_id)
    workspaces_dir = user_dir / WORKSPACES_DIRNAME
    for directory in (user_dir, workspaces_dir, base):
        _check_not_symlink(directory)
        try:
            if directory.exists() and not directory.is_dir():
                raise WorkspacePathInvalid(f"工作区路径已存在且不是目录: {directory}")
            directory.mkdir(mode=0o700, exist_ok=True)
        except WorkspacePathInvalid:
            raise
        except OSError as exc:
            raise WorkspacePathInvalid(f"无法创建工作区目录 {directory}: {exc}") from exc
        _check_not_symlink(directory)
        try:
            os.chmod(directory, 0o700)
        except OSError as exc:
            raise WorkspacePathInvalid(f"无法设置工作区权限: {exc}") from exc

    if not _is_within(base.resolve(strict=False), base_root.resolve(strict=False)):
        raise WorkspacePathInvalid("工作区目录解析到工作区根之外")
    return base


def _is_within(path: Path, base: Path) -> bool:
    return path == base or path.is_relative_to(base)


def validated_workspace_base(root: str | Path, user_id: int, workspace_id: str) -> Path:
    """返回经符号链接校验的工作区真实根（要求目录已存在）。"""
    base_root = workspace_root(root)
    base = workspace_path(base_root, user_id, workspace_id)
    # 根目录来自部署配置，允许是符号链接；只有其下的用户/工作区层必须真实。
    for directory in (
        base_root / str(user_id),
        base_root / str(user_id) / WORKSPACES_DIRNAME,
        base,
    ):
        _check_not_symlink(directory)
    try:
        resolved = base.resolve(strict=False)
    except OSError as exc:
        raise WorkspacePathInvalid(f"无法解析工作区路径: {exc}") from exc
    expected = base_root.resolve(strict=False) / str(user_id) / WORKSPACES_DIRNAME / workspace_id
    if resolved != expected or resolved == base_root.resolve(strict=False):
        raise WorkspacePathInvalid("工作区路径解析到预期目录之外")
    return resolved


def resolve_relative(base: Path, relative: str | Path | None) -> Path:
    """把工作区相对路径解析为真实路径并拒绝越界。"""
    try:
        path = _validate_relative(relative or "")
    except WorkspacePathError as exc:
        raise WorkspacePathInvalid(str(exc)) from exc
    if path == Path("."):
        return base
    try:
        candidate = (base / path).resolve(strict=False)
    except OSError as exc:
        raise WorkspacePathInvalid(f"无法解析路径 {relative}: {exc}") from exc
    if not _is_within(candidate, base):
        raise WorkspacePathInvalid(f"路径越界，拒绝访问: {relative}")
    return candidate


def pasted_path_parts(relative: str | Path | None) -> list[str] | None:
    """返回 ``pasted/`` 路径的分量；不在 ``pasted/`` 下返回 None。

    仅做路径规范化与越界字符校验，不做会话归属判断。``pasted`` 本身、
    ``pasted/<session_id>`` 与更深层路径都会返回完整分量列表，调用方据此
    校验会话前缀。
    """
    try:
        path = _validate_relative(relative or "")
    except WorkspacePathError as exc:
        raise WorkspacePathInvalid(str(exc)) from exc
    parts = list(path.parts)
    if parts and parts[0] == PASTED_DIRNAME:
        return parts
    return None


def usage(base: Path) -> tuple[int, int]:
    """统计工作区已用字节数与普通文件数量（不跟随符号链接）。"""
    if not base.exists():
        return 0, 0
    total = 0
    count = 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [name for name in dirnames if not os.path.islink(os.path.join(dirpath, name))]
        for name in filenames:
            if name.startswith(TEMP_FILE_PREFIXES):
                continue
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


def list_directory(
    base: Path, relative: str | Path | None, *, limit: int = DEFAULT_LIST_LIMIT
) -> tuple[list[dict[str, Any]], bool]:
    """列出目录项；目录排在文件前，最多 ``limit`` 项并返回是否截断。"""
    target = resolve_relative(base, relative)
    if not target.exists():
        raise WorkspacePathInvalid(f"目录不存在: {relative or '/'}")
    if not target.is_dir():
        raise WorkspacePathInvalid(f"不是目录: {relative or '/'}")

    entries: list[dict[str, Any]] = []
    # 目录与文件各最多收集 limit 项，合并后目录在前并再次截断。
    dirs: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    truncated = False
    parent = target.relative_to(base).as_posix()
    try:
        with os.scandir(target) as iterator:
            for entry in iterator:
                is_dir = entry.is_dir(follow_symlinks=False)
                group = dirs if is_dir else others
                if len(group) >= limit:
                    truncated = True
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if entry.is_symlink():
                    kind = "symlink"
                elif is_dir:
                    kind = "dir"
                elif entry.is_file(follow_symlinks=False):
                    kind = "file"
                else:
                    kind = "other"
                path = entry.name if parent in ("", ".") else f"{parent}/{entry.name}"
                group.append(
                    {
                        "name": entry.name,
                        "path": path,
                        "type": kind,
                        "size": info.st_size if kind == "file" else 0,
                        "modified_at": dt.datetime.fromtimestamp(info.st_mtime, dt.UTC).isoformat(),
                    }
                )
    except OSError as exc:
        raise WorkspacePathInvalid(f"无法读取目录: {exc}") from exc

    dirs.sort(key=lambda item: item["name"].lower())
    others.sort(key=lambda item: item["name"].lower())
    entries = dirs + others
    if len(entries) > limit:
        entries = entries[:limit]
        truncated = True
    return entries, truncated


def make_temp_upload(target_dir: Path) -> tuple[int, str]:
    """在目标目录内创建临时文件，返回 (fd, 路径)；同目录保证可原子替换。

    临时文件以 ``.workspace-upload-`` 开头，不参与配额统计。
    """
    if not target_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".workspace-upload-", dir=str(target_dir))
    return fd, name


def check_upload_quota(
    *,
    total: int,
    count: int,
    incoming: list[tuple[int, int | None]],
    max_file_bytes: int,
    max_workspace_bytes: int,
    max_workspace_files: int,
) -> None:
    """校验一批上传后的单文件/总量/文件数配额。

    ``incoming`` 是 ``(新大小, 被覆盖文件原大小或 None)`` 列表。任何一项超限
    都不应落盘；调用方负责删除临时文件。
    """
    max_file = max(1, int(max_file_bytes))
    for size, _old in incoming:
        if size > max_file:
            raise WorkspaceQuotaExceeded(f"文件超过单文件上限 {max_file} 字节（本次 {size} 字节）")
    new_total = total + sum(size - (old or 0) for size, old in incoming)
    new_count = count + sum(1 for _size, old in incoming if old is None)
    max_total = max(1, int(max_workspace_bytes))
    max_files = max(1, int(max_workspace_files))
    if new_total > max_total:
        raise WorkspaceQuotaExceeded(
            f"工作区总大小超过上限 {max_total} 字节（写入后 {new_total} 字节）"
        )
    if new_count > max_files:
        raise WorkspaceQuotaExceeded(
            f"工作区文件数超过上限 {max_files} 个（写入后 {new_count} 个）"
        )


def delete_target(base: Path, relative: str | Path | None, *, recursive: bool) -> None:
    """删除工作区内的文件或目录；不允许删除根，非空目录需显式递归。"""
    target = resolve_relative(base, relative)
    if target == base:
        raise WorkspacePathInvalid("不能删除工作区根目录")
    if not target.exists() and not target.is_symlink():
        raise WorkspacePathInvalid(f"目标不存在: {relative}")
    if target.is_symlink() or target.is_file():
        try:
            target.unlink()
        except OSError as exc:
            raise WorkspacePathInvalid(f"无法删除文件: {exc}") from exc
        return
    if not target.is_dir():
        raise WorkspacePathInvalid(f"不支持删除该类型: {relative}")
    try:
        # rmtree 不会跟随目录内的符号链接（只删除链接本身）
        if not recursive and any(target.iterdir()):
            raise WorkspacePathInvalid("目录非空，需要 recursive=true 才能删除")
        shutil.rmtree(target)
    except WorkspacePathInvalid:
        raise
    except OSError as exc:
        raise WorkspacePathInvalid(f"无法删除目录: {exc}") from exc


def remove_workspace_dir(root: str | Path, user_id: int, workspace_id: str) -> bool:
    """删除一个工作区目录；仅接受校验后的精确布局，返回是否删除。"""
    base = validated_workspace_base(root, user_id, workspace_id)
    if not base.exists():
        return False
    if base.is_symlink():
        raise WorkspacePathInvalid("工作区目录不能是符号链接")
    try:
        shutil.rmtree(base)
    except OSError as exc:
        raise WorkspacePathInvalid(f"无法删除工作区目录: {exc}") from exc
    return True


def display_relative(base: Path, path: Path) -> str:
    """把工作区内的真实路径转为 POSIX 相对路径（越界抛错）。"""
    try:
        relative = path.resolve(strict=False).relative_to(base)
    except OSError, ValueError:
        raise WorkspacePathInvalid(f"路径不在工作区内: {path}") from None
    text = relative.as_posix()
    return text or "."

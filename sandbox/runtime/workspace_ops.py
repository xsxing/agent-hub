#!/usr/bin/env python3
"""沙箱容器内的文件工具辅助程序（只用 Python 标准库）。

调用方式（由 sandbox 服务通过 ``docker exec`` 执行）::

    python3 /opt/sandbox/workspace_ops.py <file_editor|glob|grep> < arguments.json

``arguments.json`` 与 agent-runtime ``WorkspaceToolSource`` 的同名工具参数一致；
结果以 JSON 写到 stdout：``{"ok": bool, "text": str, "data": any|null}``。

安全边界：
- 只在 ``/workspace``（该会话的 workspace 子目录挂载点）内操作；
- 拒绝绝对路径、包含 ``..`` 的路径、NUL 字符与解析后逃逸到根外的符号链接；
- 单文件 / 会话总字节 / 文件数配额与 agent-runtime 保持一致；
- 结果条数与输出字节有上限，超限时返回可读的截断提示。
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import stat as stat_module
import sys
import tempfile
from pathlib import Path
from typing import Any

# ============================== 常量（与 agent-runtime 一致） ==============================

WORKSPACE_ROOT = Path("/workspace")

RESULT_LIMIT = 100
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

# 配额：单文件 1 MiB、会话总量 20 MiB、文件数 1000（agent-runtime Settings 默认值）
MAX_FILE_BYTES = 1024 * 1024
MAX_WORKSPACE_BYTES = 20 * 1024 * 1024
MAX_WORKSPACE_FILES = 1000
# 单行结果最大字符数，避免超长行撑爆响应
MAX_LINE_CHARS = 2048

DEFAULT_OUTPUT_LIMIT = 65536


class ToolError(Exception):
    """工具业务错误（返回 ok=false，不抛出到服务层）。"""


class PathError(ToolError, ValueError):
    """路径非法或越界。"""


class QuotaError(ToolError, ValueError):
    """文件大小、会话总量或文件数超过配额。"""


class ToolTimeout(Exception):
    """helper 内部执行超时（由 SIGALRM 触发）。"""


# ============================== 通用辅助 ==============================


def _output_limit() -> int:
    try:
        return max(1, int(os.environ.get("SANDBOX_OUTPUT_LIMIT", DEFAULT_OUTPUT_LIMIT)))
    except ValueError:
        return DEFAULT_OUTPUT_LIMIT


def _observation(ok: bool, text: str, data: Any = None) -> dict[str, Any]:
    return {"ok": ok, "text": text, "data": data}


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    """按 UTF-8 字节截断文本，返回 ``(文本, 是否截断)``。"""
    limit = max(1, int(limit))
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", errors="replace"), True


def _clip_line(line: str) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line
    return line[:MAX_LINE_CHARS] + "...[line truncated]"


def _validate_relative(relative: str | Path) -> Path:
    """校验工具传入的相对路径：拒绝绝对路径、``..`` 与 NUL。"""
    if isinstance(relative, Path):
        raw = str(relative)
    elif isinstance(relative, str):
        raw = relative
    else:
        raise PathError(f"路径必须是字符串，收到 {type(relative).__name__}")
    if "\x00" in raw:
        raise PathError("路径不能包含 NUL 字符")
    path = Path(raw) if raw else Path(".")
    if path.is_absolute():
        raise PathError(f"不允许绝对路径: {raw}")
    if ".." in path.parts:
        raise PathError(f"路径不能包含 ..: {raw}")
    return path


def _validate_pattern(pattern: str, *, tool: str) -> str:
    """校验 Glob/Grep 模式：必须是相对模式且不含 ``..``。"""
    if not isinstance(pattern, str) or not pattern:
        raise PathError(f"{tool} 需要非空 pattern 参数")
    if "\x00" in pattern:
        raise PathError("pattern 不能包含 NUL 字符")
    normalized = pattern.replace("\\", "/")
    if normalized.startswith("/") or Path(normalized).is_absolute():
        raise PathError(f"{tool} 的 pattern 必须是相对模式: {pattern}")
    if ".." in normalized.split("/"):
        raise PathError(f"{tool} 的 pattern 不能包含 ..: {pattern}")
    return pattern


def _match_glob_parts(path_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    """按路径分量匹配 glob，``**`` 可跨任意多级目录。"""
    if not pat_parts:
        return not path_parts
    head = pat_parts[0]
    if head == "**":
        if _match_glob_parts(path_parts, pat_parts[1:]):
            return True
        return bool(path_parts) and _match_glob_parts(path_parts[1:], pat_parts)
    if not path_parts:
        return False
    return fnmatch.fnmatchcase(path_parts[0], head) and _match_glob_parts(
        path_parts[1:], pat_parts[1:]
    )


def _match_glob(relative_path: str, pattern: str) -> bool:
    """``*`` 不跨目录，``**`` 跨目录（与 pathlib 语义一致）。"""
    path_parts = tuple(part for part in relative_path.split("/") if part not in ("", "."))
    pat_parts = tuple(part for part in pattern.split("/") if part not in ("", "."))
    return _match_glob_parts(path_parts, pat_parts)


def _include_matches(include: str, relative_path: str, name: str) -> bool:
    if fnmatch.fnmatchcase(name, include):
        return True
    return _match_glob(relative_path, include)


# ============================== 工作区对象 ==============================


class HelperWorkspace:
    """只允许在 ``root`` 内操作的路径/配额辅助对象。"""

    def __init__(self, root: str | Path = WORKSPACE_ROOT) -> None:
        self.root = Path(root)
        try:
            self.base = self.root.resolve(strict=False)
        except OSError:
            self.base = self.root
        self._max_file_bytes = MAX_FILE_BYTES
        self._max_workspace_bytes = MAX_WORKSPACE_BYTES
        self._max_workspace_files = MAX_WORKSPACE_FILES

    def resolve(self, relative: str | Path) -> Path:
        path = _validate_relative(relative)
        if path == Path("."):
            return self.base
        try:
            candidate = (self.base / path).resolve(strict=False)
        except OSError as exc:
            raise PathError(f"无法解析路径 {relative}: {exc}") from exc
        if candidate != self.base and not candidate.is_relative_to(self.base):
            raise PathError(f"路径越界，拒绝访问: {relative}")
        return candidate

    def contains(self, path: str | Path) -> bool:
        try:
            candidate = Path(path).resolve(strict=False)
        except OSError:
            return False
        return candidate == self.base or candidate.is_relative_to(self.base)

    def display(self, path: str | Path) -> str:
        try:
            relative = Path(path).resolve(strict=False).relative_to(self.base)
        except (OSError, ValueError):
            raise PathError(f"路径不在当前工作区内: {path}") from None
        return relative.as_posix() or "."

    def usage(self) -> tuple[int, int]:
        """统计普通文件字节数与数量；不跟随符号链接。"""
        if not self.base.exists():
            return 0, 0
        total = 0
        count = 0
        for dirpath, dirnames, filenames in os.walk(self.base, followlinks=False):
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
        if size > self._max_file_bytes:
            raise QuotaError(f"文件超过单文件上限 {self._max_file_bytes} 字节（本次 {size} 字节）")
        total, count = self.usage()
        existed = target.exists() and target.is_file()
        old_size = target.stat().st_size if existed else 0
        new_total = total - old_size + size
        new_count = count - (1 if existed else 0) + 1
        if new_total > self._max_workspace_bytes:
            raise QuotaError(
                f"会话总大小超过上限 {self._max_workspace_bytes} 字节（写入后 {new_total} 字节）"
            )
        if new_count > self._max_workspace_files:
            raise QuotaError(
                f"会话文件数超过上限 {self._max_workspace_files} 个（写入后 {new_count} 个）"
            )

    def read_text(self, relative: str | Path) -> str:
        target = self.resolve(relative)
        if not target.exists():
            raise ToolError(f"文件不存在: {relative}")
        if not target.is_file():
            raise ToolError(f"不是普通文件: {relative}")
        size = target.stat().st_size
        if size > self._max_file_bytes:
            raise QuotaError(f"文件超过读取上限 {self._max_file_bytes} 字节（实际 {size} 字节）")
        try:
            return target.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolError(f"文件不是合法的 UTF-8 文本: {relative}") from exc

    def write_text(self, relative: str | Path, text: str) -> Path:
        if not isinstance(text, str):
            raise ToolError("写入内容必须是字符串")
        target = self.resolve(relative)
        if target == self.base:
            raise ToolError("不能写入工作区根目录")
        if target.exists() and target.is_dir():
            raise ToolError(f"目标是目录，不能写入: {relative}")
        data = text.encode("utf-8")
        self._check_write_quota(target, len(data))

        parent = target.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"无法创建父目录: {exc}") from exc
        if not self.contains(parent):
            raise PathError(f"路径越界，拒绝写入: {relative}")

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


# ============================== file_editor ==============================


def _file_editor(workspace: HelperWorkspace, arguments: dict[str, Any]) -> dict[str, Any]:
    command = arguments.get("command")
    if command not in ("view", "create", "str_replace", "insert"):
        return _observation(False, "file_editor 的 command 必须是 view/create/str_replace/insert")
    path = arguments.get("path")
    if not isinstance(path, str) or not path:
        return _observation(False, "file_editor 需要非空 path 参数")

    if command == "view":
        content = workspace.read_text(path)
        relative = workspace.display(workspace.resolve(path))
        text, truncated = _truncate_text(f"{relative}\n{content}", _output_limit())
        if truncated:
            text += f"\n[truncated] 输出超过 {_output_limit()} 字节，已截断"
        return _observation(True, text, {"path": relative, "content": content})

    if command == "create":
        file_text = arguments.get("file_text", "")
        if not isinstance(file_text, str):
            return _observation(False, "create 的 file_text 必须是字符串")
        target = workspace.write_text(path, file_text)
        relative = workspace.display(target)
        size = len(file_text.encode("utf-8"))
        return _observation(
            True, f"已写入 {relative}（{size} 字节）", {"path": relative, "bytes": size}
        )

    if command == "str_replace":
        old_str = arguments.get("old_str")
        new_str = arguments.get("new_str")
        if not isinstance(old_str, str) or not old_str:
            return _observation(False, "str_replace 需要非空 old_str 参数")
        if not isinstance(new_str, str):
            return _observation(False, "str_replace 需要 new_str 参数")
        content = workspace.read_text(path)
        occurrences = content.count(old_str)
        if occurrences == 0:
            return _observation(False, f"未找到要替换的片段: {old_str!r}")
        if occurrences > 1:
            return _observation(False, f"片段出现 {occurrences} 次，无法唯一替换，请提供更长上下文")
        updated = content.replace(old_str, new_str, 1)
        target = workspace.write_text(path, updated)
        relative = workspace.display(target)
        size = len(updated.encode("utf-8"))
        return _observation(
            True,
            f"已替换 {relative} 中的片段（写入后 {size} 字节）",
            {"path": relative, "bytes": size},
        )

    # insert
    insert_line = arguments.get("insert_line")
    if isinstance(insert_line, bool) or not isinstance(insert_line, int):
        return _observation(False, "insert 需要整数 insert_line 参数")
    new_str = arguments.get("new_str")
    if not isinstance(new_str, str):
        return _observation(False, "insert 需要 new_str 参数")
    content = workspace.read_text(path)
    lines = content.splitlines(keepends=True)
    if insert_line < 0 or insert_line > len(lines):
        return _observation(False, f"insert_line 必须在 0..{len(lines)} 之间，收到 {insert_line}")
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
    return _observation(
        True,
        f"已在 {relative} 第 {insert_line} 行后插入内容（写入后 {size} 字节）",
        {"path": relative, "bytes": size},
    )


# ============================== glob / grep ==============================


def _relative_to_base(base: Path, path: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return path.name


def _within(base: Path, path: Path) -> bool:
    try:
        candidate = path.resolve(strict=False)
    except OSError:
        return False
    return candidate == base or candidate.is_relative_to(base)


def _is_ignored_base(workspace: HelperWorkspace, base: Path) -> bool:
    try:
        relative = base.relative_to(workspace.base)
    except ValueError:
        return True
    return any(part in IGNORED_DIRS for part in relative.parts)


def _iter_files(workspace: HelperWorkspace, base: Path, pattern: str | None):
    """遍历工作区内普通文件，跳过忽略目录、符号链接与根外路径。"""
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
            if not _within(workspace.base, full):
                continue
            if pattern is not None:
                relative = _relative_to_base(base, full)
                if not _match_glob(relative, pattern):
                    continue
            yield full


def _bounded_lines(lines: list[str]) -> tuple[str, bool]:
    text = "\n".join(lines)
    limit = _output_limit()
    text, truncated = _truncate_text(text, limit)
    if truncated:
        text += f"\n[truncated] 输出超过 {limit} 字节，已截断"
    return text, truncated


def _glob(workspace: HelperWorkspace, arguments: dict[str, Any]) -> dict[str, Any]:
    pattern = arguments.get("pattern")
    if not isinstance(pattern, str):
        return _observation(False, "glob 的 pattern 必须是字符串")
    pattern = _validate_pattern(pattern, tool="glob")
    start = arguments.get("path", ".")
    if start is None:
        start = "."
    if not isinstance(start, str):
        return _observation(False, "glob 的 path 必须是字符串")
    base = workspace.resolve(start)
    if not base.exists():
        return _observation(False, f"路径不存在: {start}")
    if _is_ignored_base(workspace, base):
        return _observation(True, "路径位于被忽略目录，未执行搜索", {"matches": []})

    matches: list[str] = []
    truncated = False
    for full in _iter_files(workspace, base, pattern):
        matches.append(_clip_line(workspace.display(full)))
        if len(matches) > RESULT_LIMIT:
            truncated = True
            break

    lines = sorted(set(matches[:RESULT_LIMIT]))
    if not lines:
        return _observation(True, "未找到匹配项", {"matches": []})
    text, text_truncated = _bounded_lines(lines)
    if truncated and not text_truncated:
        text += f"\n[truncated] 结果超过 {RESULT_LIMIT} 条，已截断"
    return _observation(
        True,
        text,
        {"matches": lines, "truncated": truncated or text_truncated},
    )


def _grep(workspace: HelperWorkspace, arguments: dict[str, Any]) -> dict[str, Any]:
    raw_pattern = arguments.get("pattern")
    if not isinstance(raw_pattern, str):
        return _observation(False, "grep 需要字符串 pattern 参数")
    try:
        regex = re.compile(raw_pattern)
    except re.error as exc:
        return _observation(False, f"正则表达式非法: {exc}")

    start = arguments.get("path", ".")
    if start is None:
        start = "."
    if not isinstance(start, str):
        return _observation(False, "grep 的 path 必须是字符串")
    include = arguments.get("include")
    if include is not None:
        include = _validate_pattern(include, tool="grep include")
    base = workspace.resolve(start)
    if not base.exists():
        return _observation(False, f"路径不存在: {start}")
    if _is_ignored_base(workspace, base):
        return _observation(True, "路径位于被忽略目录，未执行搜索", {"matches": []})

    matches: list[str] = []
    truncated = False
    for full in _iter_files(workspace, base, None):
        if include is not None:
            relative_base = _relative_to_base(base, full)
            if not _include_matches(include, relative_base, full.name):
                continue
        try:
            size = full.stat().st_size
            if size > MAX_FILE_BYTES:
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
                matches.append(_clip_line(f"{relative}:{line_number}:{line}"))
                if len(matches) > RESULT_LIMIT:
                    truncated = True
                    break
        if truncated:
            break

    if not matches:
        return _observation(True, "未找到匹配项", {"matches": []})
    lines = matches[:RESULT_LIMIT]
    text, text_truncated = _bounded_lines(lines)
    if truncated and not text_truncated:
        text += f"\n[truncated] 结果超过 {RESULT_LIMIT} 条，已截断"
    return _observation(
        True,
        text,
        {"matches": lines, "truncated": truncated or text_truncated},
    )


# ============================== 入口 ==============================


def run_tool(tool: str, arguments: Any, root: str | Path = WORKSPACE_ROOT) -> dict[str, Any]:
    """执行一个工具并返回 ``{ok,text,data}``；所有预期错误都转为 ok=false。"""
    if not isinstance(arguments, dict):
        return _observation(False, "工具参数必须是 JSON 对象")
    workspace = HelperWorkspace(root)
    handlers = {
        "file_editor": _file_editor,
        "glob": _glob,
        "grep": _grep,
    }
    handler = handlers.get(tool)
    if handler is None:
        return _observation(False, f"未知的工作区工具: {tool}")

    try:
        return handler(workspace, arguments)
    except ToolTimeout:
        raise
    except PathError as exc:
        return _observation(False, f"路径不安全，已拒绝: {exc}")
    except QuotaError as exc:
        return _observation(False, f"工作区配额超限: {exc}")
    except ToolError as exc:
        return _observation(False, str(exc))
    except (OSError, ValueError, UnicodeError) as exc:
        return _observation(False, f"工具执行失败: {exc}")
    except Exception as exc:  # noqa: BLE001 - helper 边界不允许把异常抛给服务
        return _observation(False, f"工具执行异常: {type(exc).__name__}")


def _emit(result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def _timeout_seconds() -> int:
    try:
        return max(1, int(os.environ.get("SANDBOX_EXEC_TIMEOUT", "30")))
    except ValueError:
        return 30


def _install_alarm() -> None:
    try:
        import signal
    except ImportError:  # pragma: no cover - 非 POSIX
        return

    def _on_alarm(signum: int, frame: Any) -> None:
        raise ToolTimeout("工具执行超时")

    try:
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(_timeout_seconds())
    except (AttributeError, OSError):  # pragma: no cover - 非 POSIX
        pass


def _cancel_alarm() -> None:
    try:
        import signal
    except ImportError:  # pragma: no cover
        return
    try:
        signal.alarm(0)
    except (AttributeError, OSError):  # pragma: no cover
        pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in ("file_editor", "glob", "grep"):
        _emit(_observation(False, "workspace_ops 需要一个工具名: file_editor/glob/grep"))
        return 2
    tool = args[0]

    raw = sys.stdin.buffer.read()
    try:
        arguments = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        _emit(_observation(False, "工具参数不是合法 JSON"))
        return 2
    if not isinstance(arguments, dict):
        _emit(_observation(False, "工具参数必须是 JSON 对象"))
        return 2

    _install_alarm()
    try:
        result = run_tool(tool, arguments)
    except ToolTimeout:
        result = _observation(False, f"[timeout] 工具执行超时（超过 {_timeout_seconds()} 秒）")
    finally:
        _cancel_alarm()
    _emit(result)
    return 0


if __name__ == "__main__":  # pragma: no cover - 由 docker exec 调用
    raise SystemExit(main())

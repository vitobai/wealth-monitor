from __future__ import annotations

import os
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
IGNORED_DIRS = {".git", ".venv", "__pycache__", "build", "dist", ".pytest_cache"}
FORBIDDEN_SUFFIXES = {
    ".sqlite",
    ".sqlite-wal",
    ".sqlite-shm",
    ".db",
    ".pdf",
    ".ndjson",
    ".bak",
    ".log",
}
PRIVATE_PATHS = (
    ("/" + "Users" + "/").encode(),
    ("C:" + "\\Users" + "\\").encode(),
)
SECRET_PATTERNS = (
    re.compile(rb"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(rb"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(rb"\bAKIA[A-Z0-9]{16}\b"),
    re.compile(rb"\b\d{14,19}\b"),
)


def main() -> None:
    problems: list[str] = []
    for directory, names, files in os.walk(ROOT):
        names[:] = [name for name in names if name not in IGNORED_DIRS]
        for name in files:
            path = Path(directory, name)
            relative = path.relative_to(ROOT)
            lower_name = path.name.lower()
            if any(lower_name.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
                problems.append(f"不应公开的数据文件：{relative}")
                continue
            payload = path.read_bytes()
            if any(fragment in payload for fragment in PRIVATE_PATHS):
                problems.append(f"包含本机绝对用户路径：{relative}")
            if any(pattern.search(payload) for pattern in SECRET_PATTERNS):
                problems.append(f"包含疑似凭据或长账号：{relative}")
    if problems:
        raise SystemExit("\n".join(problems))
    print("公开目录检查通过：未发现数据库、账单、本机用户路径或高风险凭据模式。")


if __name__ == "__main__":
    main()

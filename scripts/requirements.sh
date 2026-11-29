#!/usr/bin/env bash
# 从 uv.lock 导出各后端子项目的 requirements.txt（只给 Docker 构建用）。
# 产物带精确版本与哈希，镜像里用 `pip install --require-hashes -r requirements.txt`
# 安装，不装 uv；依赖一变就重新运行本脚本并一起提交，不要手改导出文件。
# Agent Runtime 子项目出现后加进下面列表即可自动包含。
set -euo pipefail
cd "$(dirname "$0")/.."

# 包名: 子项目目录
members=(
    "hub-server:hub-server"
    "tool-bridge:tool-bridge"
    "agent-runtime:agent-runtime"
    "sandbox:sandbox"
)

for item in "${members[@]}"; do
    package="${item%%:*}"
    dir="${item##*:}"
    if [ ! -d "$dir" ]; then
        echo "跳过 $package（目录 $dir 还不存在）"
        continue
    fi
    echo "导出 $package -> $dir/requirements.txt"
    uv export --frozen --no-dev --no-emit-workspace --format requirements.txt \
        --package "$package" --output-file "$dir/requirements.txt" --quiet
done

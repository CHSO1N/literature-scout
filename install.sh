#!/usr/bin/env bash
# Literature Scout 一键安装脚本。
#
# 用法:
#   bash install.sh                         # 克隆/更新到默认技能目录，并安装依赖
#   bash install.sh [技能父目录]            # 安装到指定目录下的 literature-scout/
#   bash install.sh --in-place              # 在当前已克隆/解压的目录内只装依赖
#
# 环境变量:
#   LITSCOUT_SKILL_DIR  显式指定技能目录（其下的 literature-scout/）
set -euo pipefail

REPO_URL="https://github.com/CHSO1N/literature-scout.git"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

detect_default_parent() {
    # 1) 环境变量显式指定
    if [ -n "${LITSCOUT_SKILL_DIR:-}" ]; then
        echo "${LITSCOUT_SKILL_DIR}"
        return
    fi
    # 2) macOS Doubao 客户端默认技能目录
    local mac_dir="$HOME/Library/Application Support/Doubao/Default/.doubao/agent_mode/workspace/.user_skills"
    if [ -d "$(dirname "$mac_dir")" ] || [ -d "$HOME/Library/Application Support/Doubao" ]; then
        echo "$mac_dir"
        return
    fi
    # 3) 通用回退目录
    echo "$HOME/.doubao/agent_mode/workspace/.user_skills"
}

install_deps() {
    local skill_dir="$1"
    local venv_dir="$skill_dir/.venv-litscout"

    if [ ! -f "$skill_dir/scripts/litscout.py" ]; then
        echo "错误：未找到 scripts/litscout.py，请确认技能目录完整。" >&2
        exit 1
    fi

    if [ ! -d "$venv_dir" ]; then
        echo "→ 创建虚拟环境：$venv_dir"
        python3 -m venv "$venv_dir"
    else
        echo "→ 复用已有虚拟环境：$venv_dir"
    fi

    local pip="$venv_dir/bin/pip"
    "$pip" install --upgrade pip
    if ! "$pip" install -r "$skill_dir/requirements.txt"; then
        echo "提示：完整依赖（含 pymupdf）安装失败，回退为纯 Python 依赖 pypdf..." >&2
        "$pip" install "pypdf>=4.0"
    fi

    echo
    echo "安装完成。技能目录：$skill_dir"
    echo "验证命令："
    echo "  \"$venv_dir/bin/python\" \"$skill_dir/scripts/litscout.py\" --help"
}

if [ "${1:-}" = "--in-place" ]; then
    install_deps "$SCRIPT_DIR"
    exit 0
fi

if [ -f "$SCRIPT_DIR/SKILL.md" ]; then
    # 从已克隆/解压的仓库内运行：就地安装依赖。
    install_deps "$SCRIPT_DIR"
    exit 0
fi

parent_dir="${1:-$(detect_default_parent)}"
skill_dir="$parent_dir/literature-scout"
mkdir -p "$parent_dir"

if [ -d "$skill_dir/.git" ]; then
    echo "→ 已有仓库，执行 git pull 更新：$skill_dir"
    git -C "$skill_dir" pull --ff-only
elif [ -d "$skill_dir" ]; then
    echo "错误：$skill_dir 已存在且不是 git 仓库，请先改名或删除后重试。" >&2
    exit 1
else
    echo "→ 克隆仓库到：$skill_dir"
    git clone "$REPO_URL" "$skill_dir"
fi

install_deps "$skill_dir"

#!/usr/bin/env bash
###############################################################################
# detect-dsh.sh — 纯检测脚本：发现本地 DeepSeek Harness 的【路径 + node + 端口】
#
# 只做检测，不做任何安装 / 修改 / 启动操作。
#
# 检测目标（按可靠性从高到低）：
#   A. 正在运行的 harness 进程        → 拿到它用的 node + 实际监听端口（端口动态发现，不写死）
#   B. PATH 里的 dsh + 当前 node（>=22）
#   C. 遍历 nvm 各 node 版本，找装了 dsh 且 >=22 的组合，并实跑 --version 验证
#
# DSH Desktop 运行时由 A 识别：必须先打开桌面应用并启动 Harness。检测器会从
# 它实际运行的 Node、DSH 入口和 DSH_HOME 继续执行，避免把桌面版误判成“未安装”。
#
# 输出（stdout，KEY=VALUE，便于程序解析）：
#   DSH_STATUS      = ready | need_node22 | not_installed
#   DSH_NODE_BIN    = 可正常运行 dsh 的 node 可执行文件（ready 时有值）
#   DSH_NODE_VER    = 该 node 版本
#   DSH_BIN         = dsh 入口 bin.js 路径（ready 时有值）
#   DSH_VERSION     = dsh 版本号（ready 时有值）
#   DSH_HOME        = DSH 配置根目录（默认 ~/.dsh）
#   DSH_SOURCE      = 检测来源说明
#   DSH_RUNNING     = yes | no （是否发现正在运行的 harness）
#   DSH_RUN_PID     = 运行中 harness 的 PID（running 时有值）
#   DSH_RUN_PORTS   = 运行中 harness 监听的端口列表，空格分隔（动态发现）
#   DSH_MESSAGE     = 人类可读说明
#
# 退出码：0=ready / 2=need_node22 / 3=not_installed
###############################################################################

set -uo pipefail

MIN_NODE_MAJOR=22
DSH_HOME="${DSH_HOME:-$HOME/.dsh}"
DSH_ENTRY_REL="lib/node_modules/@deepseek-ai/dsh/lib/bin.js"

node_major() { "$1" -p "process.versions.node.split('.')[0]" 2>/dev/null || echo 0; }

# 给定 node 可执行文件，推出同版本目录下的 dsh 入口
dsh_entry_for_node() {
  local nodebin="$1" node_dir entry
  node_dir="$(dirname "$(dirname "$nodebin")")"
  entry="$node_dir/$DSH_ENTRY_REL"
  [ -f "$entry" ] && printf '%s' "$entry"
}

# 给定 dsh 入口，推出安装它的同版本 node 可执行文件
node_for_dsh_entry() {
  local entry="$1" node_root nodebin
  node_root="${entry%/$DSH_ENTRY_REL}"
  nodebin="$node_root/bin/node"
  [ -x "$nodebin" ] && printf '%s' "$nodebin"
}

# 静态读取 DSH package.json 版本；检测阶段不执行 DSH 代码
verify_dsh() {
  local entry="$2" package_json version
  package_json="${entry%/lib/bin.js}/package.json"
  [ -f "$package_json" ] || return 0
  version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$package_json" | head -1)"
  printf '%s' "$version"
}

resolve_dsh_entry() {
  local command_path="$1" target combined
  if [ -L "$command_path" ]; then
    target="$(readlink "$command_path" 2>/dev/null || true)"
    [ -n "$target" ] || return 0
    case "$target" in
      /*) printf '%s' "$target" ;;
      *)
        combined="$(dirname "$command_path")/$target"
        printf '%s/%s' "$(cd "$(dirname "$combined")" && pwd -P)" "$(basename "$combined")"
        ;;
    esac
  elif [ -f "$command_path" ]; then
    printf '%s' "$command_path"
  fi
}

# 动态发现某进程监听的端口（不依赖固定 3080）
ports_of_pid() {
  command -v lsof >/dev/null 2>&1 || return 0
  lsof -nP -iTCP -sTCP:LISTEN -a -p "$1" 2>/dev/null \
    | awk 'NR>1 {print $9}' | sed 's/.*://' | sort -un | tr '\n' ' ' | sed 's/ *$//'
}

# ---------------------------- 结果变量 --------------------------------------
NODE_BIN=""; DSH_ENTRY=""; DSH_VERSION=""; DSH_SOURCE=""
RUNNING="no"; RUN_PID=""; RUN_PIDS=""; RUN_PORTS=""
PROCESSES_JSON="[]"; REJECTED_PROCESSES_JSON="[]"; PROCESS_COUNT="0"
ANY_DSH_INSTALLED="no"

###############################################################################
# A. 优先：结构化盘点全部运行中的 DSH 进程
###############################################################################
if command -v pgrep >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
  run_pids="$(pgrep -f '(@deepseek-ai/dsh/lib/bin.js|/bin/dsh)([[:space:]]|$)' 2>/dev/null || true)"
  process_args=""
  for pid in $run_pids; do
    case "$pid" in
      *[!0-9]*|'') continue ;;
      *) process_args="$process_args --pid $pid" ;;
    esac
  done
  # PID 仅为十进制数字；此处不使用 eval，也不把进程环境值输出到检测结果。
  if [ -n "$process_args" ]; then
    process_output="$(python3 "$(dirname "$0")/dsh_process.py" --detector-lines $process_args 2>/dev/null || true)"
  else
    process_output="$(python3 "$(dirname "$0")/dsh_process.py" --detector-lines 2>/dev/null || true)"
  fi
  RUNNING="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_RUNNING=//p' | head -1)"
  RUN_PID="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_RUN_PID=//p' | head -1)"
  RUN_PIDS="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_RUN_PIDS=//p' | head -1)"
  RUN_PORTS="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_RUN_PORTS=//p' | head -1)"
  PROCESS_COUNT="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_PROCESS_COUNT=//p' | head -1)"
  PROCESSES_JSON="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_PROCESSES_JSON=//p' | head -1)"
  REJECTED_PROCESSES_JSON="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_REJECTED_PROCESSES_JSON=//p' | head -1)"
  runtime_node="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_RUNTIME_NODE_BIN=//p' | head -1)"
  runtime_dsh="$(printf '%s\n' "$process_output" | sed -n 's/^DSH_RUNTIME_DSH_BIN=//p' | head -1)"
  [ -n "$RUNNING" ] || RUNNING="no"
  [ -n "$PROCESS_COUNT" ] || PROCESS_COUNT="0"
  [ -n "$PROCESSES_JSON" ] || PROCESSES_JSON="[]"
  [ -n "$REJECTED_PROCESSES_JSON" ] || REJECTED_PROCESSES_JSON="[]"
  if [ -n "$runtime_node" ] && [ -n "$runtime_dsh" ] \
     && [ "$(node_major "$runtime_node")" -ge "$MIN_NODE_MAJOR" ] 2>/dev/null; then
    v="$(verify_dsh "$runtime_node" "$runtime_dsh")"
    if [ -n "$v" ]; then
      NODE_BIN="$runtime_node"; DSH_ENTRY="$runtime_dsh"; DSH_VERSION="$v"
      DSH_SOURCE="结构化运行进程盘点"
      ANY_DSH_INSTALLED="yes"
    fi
  fi
fi

###############################################################################
# B. 次选：PATH 里的 dsh + 安装它的同版本 node（>=22）
###############################################################################
if [ -z "$NODE_BIN" ] && command -v dsh >/dev/null 2>&1; then
  entry="$(resolve_dsh_entry "$(command -v dsh)" || true)"
  [ -f "$entry" ] && ANY_DSH_INSTALLED="yes"
  cur_node="$(node_for_dsh_entry "$entry" || true)"
  if [ -f "$entry" ] && [ -n "$cur_node" ] \
     && [ "$(node_major "$cur_node")" -ge "$MIN_NODE_MAJOR" ] 2>/dev/null; then
    v="$(verify_dsh "$cur_node" "$entry")"
    if [ -n "$v" ]; then
      NODE_BIN="$cur_node"; DSH_ENTRY="$entry"; DSH_VERSION="$v"
      DSH_SOURCE="PATH 中的 dsh + 同版本 node"
    fi
  fi
fi

###############################################################################
# C. 兜底：遍历 nvm 各 node 版本，找可运行组合
###############################################################################
if [ -z "$NODE_BIN" ] && [ -d "$HOME/.nvm/versions/node" ]; then
  for d in "$HOME/.nvm/versions/node"/*/; do
    d="${d%/}"
    nodebin="$d/bin/node"
    [ -x "$nodebin" ] || continue
    entry="$(dsh_entry_for_node "$nodebin" || true)"
    [ -n "$entry" ] && ANY_DSH_INSTALLED="yes"
    [ -n "$entry" ] || continue
    [ "$(node_major "$nodebin")" -ge "$MIN_NODE_MAJOR" ] 2>/dev/null || continue
    v="$(verify_dsh "$nodebin" "$entry")"
    [ -n "$v" ] || continue
    NODE_BIN="$nodebin"; DSH_ENTRY="$entry"; DSH_VERSION="$v"
    DSH_SOURCE="nvm 版本目录扫描 ($(basename "$d"))"
    break
  done
fi

###############################################################################
# 输出结果
###############################################################################
echo "DSH_HOME=$DSH_HOME"
echo "DSH_RUNNING=$RUNNING"
echo "DSH_PROCESS_COUNT=$PROCESS_COUNT"
echo "DSH_PROCESSES_JSON=$PROCESSES_JSON"
echo "DSH_REJECTED_PROCESSES_JSON=$REJECTED_PROCESSES_JSON"
[ -n "$RUN_PID" ]   && echo "DSH_RUN_PID=$RUN_PID"
[ -n "$RUN_PIDS" ]  && echo "DSH_RUN_PIDS=$RUN_PIDS"
[ -n "$RUN_PORTS" ] && echo "DSH_RUN_PORTS=$RUN_PORTS"

if [ -n "$NODE_BIN" ]; then
  echo "DSH_STATUS=ready"
  echo "DSH_NODE_BIN=$NODE_BIN"
  echo "DSH_NODE_VER=$("$NODE_BIN" -v 2>/dev/null)"
  echo "DSH_BIN=$DSH_ENTRY"
  echo "DSH_VERSION=$DSH_VERSION"
  echo "DSH_SOURCE=$DSH_SOURCE"
  echo "DSH_MESSAGE=已找到可用 DSH：node=$("$NODE_BIN" -v) dsh=v${DSH_VERSION}。来源：${DSH_SOURCE}"
  exit 0
elif [ "$ANY_DSH_INSTALLED" = "yes" ]; then
  echo "DSH_STATUS=need_node22"
  echo "DSH_MESSAGE=检测到已安装 DSH，但缺少 node>=$MIN_NODE_MAJOR 的可运行环境（v20/v18 会崩溃）。请安装/切换：nvm install $MIN_NODE_MAJOR && nvm use $MIN_NODE_MAJOR"
  exit 2
else
  echo "DSH_STATUS=not_installed"
  echo "DSH_MESSAGE=未检测到可运行 DSH。若使用 DSH Desktop，请先打开桌面应用并启动 Harness 后重新检测；若使用 CLI，请先确保 node>=$MIN_NODE_MAJOR，再按 DeepSeek Harness 官方文档自行安装受支持版本（CLI web/headless/harness：>=0.1.0-rc.6 <0.2.0）。本检测脚本不执行任何安装。"
  exit 3
fi

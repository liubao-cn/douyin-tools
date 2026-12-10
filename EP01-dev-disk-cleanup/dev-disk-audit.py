#!/usr/bin/env python3
"""开发机磁盘全平台体检与安全清理脚本（macOS / Windows / Linux 通用）。

核心设计原则：
1. 默认纯只读体检（不传 --clean 绝不修改或删除任何文件）。
2. 覆盖五大开发空间大户：
   - 多开 Git 工作树（支持多远端与 Squash/Rebase 合并识别；未合并、有改动或被占用一律锁定保护）
   - 全球通用语言包缓存（npm / pnpm / yarn / pip / uv / Cargo / Homebrew 下载缓存）
   - 下载目录内部重复副本（如 `xxx (1).zip`）及与归档目录 sha256 一致的冗余文件
   - Docker 未挂载闲置卷与构建缓存
   - 老项目长期闲置的依赖与编译目录（仅作提示，不进自动清理）
3. 显式传入 --clean 时，需人工确认并做逐项二次复核；文件与缓存优先移入系统回收站/废纸篓，绝不盲目硬删。
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime


@dataclass
class AuditItem:
    category: str
    title: str
    bytes_est: int
    status: str  # 'safe' | 'locked' | 'info'
    reason: str
    action_kind: str = ''  # 'worktree' | 'trash_file' | 'trash_dir' | 'docker_vol' | 'docker_cache'
    target: str = ''
    meta: dict | None = None


PROJECT_CACHE_NAMES = {'node_modules', '.next', 'target', '.venv', 'venv', 'dist', 'build', 'Pods', '__pycache__'}
UNITS = {'B': 1, 'kB': 1000, 'KB': 1000, 'MB': 1000 ** 2, 'GB': 1000 ** 3, 'TB': 1000 ** 4}


def run_cmd(cmd, cwd=None, timeout=20, env=None):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors='replace', timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(cmd, 127, '', str(exc))


def human_size(num: int) -> str:
    n = float(max(0, num))
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.2f} {unit}' if unit in ('GB', 'TB') else f'{n:.1f} {unit}'
        n /= 1024
    return f'{num} B'


def parse_docker_size(text: str) -> int:
    m = re.fullmatch(r'([\d.]+)\s*(B|kB|KB|MB|GB|TB)', (text or '').strip())
    return int(round(float(m.group(1)) * UNITS[m.group(2)])) if m else 0


def dir_bytes(path: str) -> int:
    total = 0
    for root, _, names in os.walk(path):
        for name in names:
            p = os.path.join(root, name)
            try:
                if not os.path.islink(p):
                    st = os.lstat(p)
                    total += getattr(st, 'st_blocks', 0) * 512 if hasattr(st, 'st_blocks') else st.st_size
            except OSError:
                pass
    return total


def active_process_cwds() -> tuple[list[str], bool]:
    if sys.platform == 'win32':
        return [], False
    lsof = '/usr/sbin/lsof' if os.path.exists('/usr/sbin/lsof') else 'lsof'
    res = run_cmd([lsof, '-d', 'cwd', '-Fn'], timeout=30)
    if res.returncode != 0 and not res.stdout:
        return [], False
    return [os.path.realpath(line[1:]) for line in res.stdout.splitlines() if line.startswith('n/')], True


def discover_repos(explicit_roots: list[str]) -> list[str]:
    """发现要扫描的目录与仓库列表（不传 --projects 时自动探测常见开发目录，避免扫整盘）。"""
    repos: list[str] = []
    seen: set[str] = set()

    def add_repo(path: str):
        real = os.path.realpath(path)
        if os.path.isdir(os.path.join(real, '.git')) and real not in seen:
            seen.add(real)
            repos.append(real)

    def scan_depth(base: str, max_depth: int):
        if not base or not os.path.isdir(base):
            return
        real_base = os.path.realpath(base)
        if os.path.isdir(os.path.join(real_base, '.git')):
            add_repo(real_base)
            return
        if max_depth <= 0:
            return
        try:
            entries = sorted(os.listdir(real_base))
        except OSError:
            return
        for entry in entries:
            if entry.startswith('.') or entry in PROJECT_CACHE_NAMES:
                continue
            sub = os.path.join(real_base, entry)
            if os.path.isdir(sub) and not os.path.islink(sub):
                if os.path.isdir(os.path.join(sub, '.git')):
                    add_repo(sub)
                elif max_depth > 1:
                    scan_depth(sub, max_depth - 1)

    if explicit_roots:
        for r in explicit_roots:
            scan_depth(os.path.expanduser(r), max_depth=2)
        return repos

    home = os.path.expanduser('~')
    primary_candidates = [
        'Projects', 'projects', 'Code', 'code', 'Workspace', 'workspace',
        'Work', 'work', 'dev', 'Dev', 'AI', 'src', 'repos', os.path.join('source', 'repos'),
    ]
    for rel in primary_candidates:
        scan_depth(os.path.join(home, rel), max_depth=2)
    for shallow_rel in ('Desktop', 'Documents'):
        scan_depth(os.path.join(home, shallow_rel), max_depth=1)

    if sys.platform == 'win32':
        for drive in ('C:', 'D:', 'E:'):
            for folder in ('Projects', 'Code', 'workspace', 'dev', 'repos'):
                scan_depth(os.path.join(drive + os.sep, folder), max_depth=2)
    return repos


def find_main_ref(repo: str, fetch: bool = False) -> str | None:
    """按优先级识别主干引用（兼容 gitlab/origin/upstream 与任意默认分支）。"""
    remotes_raw = run_cmd(['git', '-C', repo, 'remote']).stdout.split()
    preferred = [r for r in ('gitlab', 'origin', 'upstream') if r in remotes_raw]
    remotes = preferred + [r for r in remotes_raw if r not in preferred]

    for remote in remotes:
        sym = run_cmd(['git', '-C', repo, 'symbolic-ref', '-q', f'refs/remotes/{remote}/HEAD']).stdout.strip()
        if sym.startswith('refs/remotes/'):
            ref = sym.removeprefix('refs/remotes/')
            branch = ref.split('/', 1)[1] if '/' in ref else ref
            if fetch:
                run_cmd(['git', '-C', repo, 'fetch', remote, branch, '--quiet'], timeout=45)
            if run_cmd(['git', '-C', repo, 'rev-parse', '--verify', '-q', ref]).returncode == 0:
                return ref
        for branch in ('main', 'master'):
            ref = f'{remote}/{branch}'
            if fetch:
                run_cmd(['git', '-C', repo, 'fetch', remote, branch, '--quiet'], timeout=45)
            if run_cmd(['git', '-C', repo, 'rev-parse', '--verify', '-q', ref]).returncode == 0:
                return ref

    for local in ('main', 'master'):
        if run_cmd(['git', '-C', repo, 'rev-parse', '--verify', '-q', local]).returncode == 0:
            return local
    return None


def is_branch_merged(repo: str, branch: str, main_ref: str) -> str | None:
    """识别标准祖先合入与 Squash/Rebase 合入（Git >= 2.38 支持 merge-tree --write-tree）。"""
    if run_cmd(['git', '-C', repo, 'merge-base', '--is-ancestor', branch, main_ref]).returncode == 0:
        return 'ancestor'
    merged = run_cmd(['git', '-C', repo, 'merge-tree', '--write-tree', main_ref, branch], timeout=25)
    main_tree = run_cmd(['git', '-C', repo, 'rev-parse', f'{main_ref}^{{tree}}']).stdout.strip()
    if merged.returncode == 0 and main_tree and merged.stdout.split('\n', 1)[0].strip() == main_tree:
        return 'squash_or_rebase'
    return None


def list_worktrees(repo: str) -> list[dict]:
    wt_raw = run_cmd(['git', '-C', repo, 'worktree', 'list', '--porcelain']).stdout
    entries, cur = [], None
    for line in wt_raw.splitlines() + ['']:
        key, _, val = line.partition(' ')
        if key == 'worktree':
            cur = {'path': val, 'head': None, 'branch': None, 'locked': False, 'prunable': False}
        elif cur is None:
            continue
        elif key == 'HEAD':
            cur['head'] = val
        elif key == 'branch':
            cur['branch'] = val.removeprefix('refs/heads/')
        elif key in ('locked', 'prunable'):
            cur[key] = True
        elif not line:
            entries.append(cur)
            cur = None
    return entries


def scan_projects(explicit_roots: list[str], fetch: bool = False) -> list[AuditItem]:
    repos = discover_repos(explicit_roots)
    if not repos:
        return []

    cwds, has_lsof = active_process_cwds()
    items: list[AuditItem] = []
    known_wt_roots: set[str] = set()

    for repo in repos:
        repo_name = os.path.basename(repo)
        main_ref = find_main_ref(repo, fetch=fetch)
        entries = list_worktrees(repo)

        for idx, wt in enumerate(entries):
            real_wt = os.path.realpath(wt['path']) if os.path.exists(wt['path']) else wt['path']
            if idx == 0:
                continue
            known_wt_roots.add(real_wt)
            branch = wt['branch'] or '(detached)'
            size = dir_bytes(wt['path']) if os.path.isdir(wt['path']) else 0
            in_use = has_lsof and any(c == real_wt or c.startswith(real_wt + os.sep) for c in cwds)
            dirty = bool(os.path.isdir(wt['path']) and run_cmd(['git', '-C', wt['path'], 'status', '--porcelain']).stdout.strip())
            has_stash = bool(wt['branch'] and wt['branch'] in run_cmd(['git', '-C', repo, 'stash', 'list', '--format=%gs']).stdout)
            merged_mode = is_branch_merged(repo, wt['branch'], main_ref) if (wt['branch'] and main_ref) else None

            if wt['locked']:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', '已加 git lock，跳过'))
            elif wt['prunable']:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', '工作树目录已缺失（建议手工 git worktree prune）'))
            elif in_use:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', '进程正在占用目录，跳过'))
            elif dirty:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', '存在未提交改动，跳过'))
            elif has_stash:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', '存在未清理的 git stash，跳过'))
            elif not main_ref:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', '未识别到远端或本地主干分支，跳过'))
            elif not merged_mode:
                items.append(AuditItem('Git 工作树', f'{repo_name} · {branch}', size, 'locked', f'尚未合入 {main_ref}，跳过'))
            else:
                mode_zh = '完全包含在主干历史中' if merged_mode == 'ancestor' else '合并后与主干内容一致(squash/rebase)'
                note = f'{mode_zh}（{main_ref}），零改动'
                if not has_lsof:
                    note += '；当前平台未跑 lsof，清理前请关闭占用窗口'
                items.append(AuditItem(
                    'Git 工作树', f'{repo_name} · {branch}', size, 'safe', note,
                    action_kind='worktree', target=wt['path'], meta={'repo': repo, 'branch': wt['branch'], 'main_ref': main_ref},
                ))

    # 扫描独立项目或主仓库下长期闲置的依赖/构建目录（已纳入 worktree 统计的子树不再重复列出）
    for repo in repos:
        real_repo = os.path.realpath(repo)
        if real_repo in known_wt_roots:
            continue
        repo_name = os.path.basename(repo)
        try:
            entries = sorted(os.listdir(repo))
        except OSError:
            continue
        for entry in entries:
            if entry not in PROJECT_CACHE_NAMES:
                continue
            full = os.path.join(repo, entry)
            if not (os.path.isdir(full) and not os.path.islink(full)):
                continue
            sz = dir_bytes(full)
            if sz >= 200 * 1024 * 1024:
                age_days = max(0, int((datetime.now().timestamp() - os.path.getmtime(repo)) // 86400))
                items.append(AuditItem(
                    '老项目依赖提示', f'{repo_name}/{entry}', sz, 'info',
                    f'目录最近修改于 {age_days} 天前（按需手动移入回收站，随时可重装）',
                ))
    return items


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(4 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def scan_downloads(downloads_dir: str, archive_dir: str) -> list[AuditItem]:
    if not downloads_dir or not os.path.isdir(downloads_dir):
        return []
    items: list[AuditItem] = []

    by_size: dict[int, list[str]] = {}
    for root, _, names in os.walk(downloads_dir):
        for n in names:
            if n in ('.DS_Store', 'Thumbs.db'):
                continue
            p = os.path.join(root, n)
            if os.path.isfile(p) and not os.path.islink(p):
                sz = os.path.getsize(p)
                if sz >= 1024 * 1024:
                    by_size.setdefault(sz, []).append(p)

    seen_hashes: dict[str, str] = {}
    digest_cache: dict[str, str] = {}

    def digest(p: str) -> str:
        if p not in digest_cache:
            digest_cache[p] = sha256_file(p)
        return digest_cache[p]

    flagged: set[str] = set()
    for sz, paths in sorted(by_size.items()):
        if len(paths) < 2:
            continue
        for p in sorted(paths, key=lambda x: (len(os.path.basename(x)), os.path.getmtime(x))):
            h = digest(p)
            if h in seen_hashes:
                rel = os.path.relpath(p, downloads_dir)
                keep = seen_hashes[h]
                keep_rel = os.path.relpath(keep, downloads_dir)
                flagged.add(p)
                items.append(AuditItem(
                    '下载重复包', rel, sz, 'safe',
                    f'与同目录「{keep_rel}」sha256 一致（移入回收站）',
                    action_kind='trash_file', target=p, meta={'sha256': h, 'keep': keep},
                ))
            else:
                seen_hashes[h] = p

    if archive_dir and os.path.isdir(archive_dir):
        arch_by_size: dict[int, list[str]] = {}
        for root, _, names in os.walk(archive_dir):
            for n in names:
                if n in ('.DS_Store', 'Thumbs.db'):
                    continue
                p = os.path.join(root, n)
                if os.path.isfile(p) and not os.path.islink(p):
                    sz = os.path.getsize(p)
                    if sz > 0:
                        arch_by_size.setdefault(sz, []).append(p)
        for root, _, names in os.walk(downloads_dir):
            for n in sorted(names):
                p = os.path.join(root, n)
                if p in flagged or not (os.path.isfile(p) and not os.path.islink(p)):
                    continue
                sz = os.path.getsize(p)
                if sz in arch_by_size:
                    h = digest(p)
                    match = next((c for c in sorted(arch_by_size[sz]) if digest(c) == h), None)
                    if match:
                        rel = os.path.relpath(p, downloads_dir)
                        items.append(AuditItem(
                            '已归档下载件', rel, sz, 'safe',
                            '归档目录存在 sha256 一致副本（移入回收站）',
                            action_kind='trash_file', target=p, meta={'sha256': h, 'keep': match},
                        ))
    return items


def scan_pkg_caches() -> list[AuditItem]:
    """扫描全平台常见开发包管理器全局下载缓存（仅收录 ≥50MB 且可安全重下的纯缓存）。"""
    home = os.path.expanduser('~')
    local_app = os.environ.get('LOCALAPPDATA', os.path.join(home, 'AppData', 'Local'))

    items: list[AuditItem] = []
    seen_dirs: set[str] = set()
    min_bytes = 50 * 1024 * 1024

    def is_nested_or_seen(real: str) -> bool:
        for existing in seen_dirs:
            if real == existing or real.startswith(existing + os.sep) or existing.startswith(real + os.sep):
                return True
        return False

    # 1. pnpm store（内容寻址硬链接库：只测最外层 store，清理走 pnpm store prune 仅删孤儿包，不直接整目录移废纸篓）
    pnpm_candidates = []
    pnpm_res = run_cmd(['pnpm', 'store', 'path'], timeout=4)
    if pnpm_res.returncode == 0 and pnpm_res.stdout.strip():
        pnpm_candidates.append(pnpm_res.stdout.strip().splitlines()[-1])
    pnpm_candidates.extend([
        os.path.join(home, 'Library', 'pnpm', 'store'),
        os.path.join(home, '.local', 'share', 'pnpm', 'store'),
        os.path.join(local_app, 'pnpm', 'store'),
    ])
    for raw_path in pnpm_candidates:
        if not raw_path or not os.path.isdir(raw_path) or os.path.islink(raw_path):
            continue
        real = os.path.realpath(raw_path)
        if is_nested_or_seen(real):
            continue
        seen_dirs.add(real)
        sz = dir_bytes(real)
        if sz >= min_bytes:
            items.append(AuditItem(
                '全局包缓存', f'pnpm 全局存储 ({real})', sz, 'safe',
                '清理无项目引用的孤儿包（执行 pnpm store prune，不破坏现有硬链接）',
                action_kind='pnpm_prune', target=real,
            ))
        break

    # 2. 纯下载/构建缓存目录（非硬链接引用，可安全直接移入系统回收站）
    candidates: list[tuple[str, list[str], str]] = [
        ('npm 下载缓存', [os.path.join(home, '.npm', '_cacache'), os.path.join(local_app, 'npm-cache', '_cacache')], '纯下载压缩包缓存，安全可清'),
        ('Yarn 缓存', [os.path.join(home, 'Library', 'Caches', 'Yarn'), os.path.join(home, '.cache', 'yarn'), os.path.join(local_app, 'Yarn', 'Cache')], '离线包缓存，安全可清'),
        ('pip 下载缓存', [os.path.join(home, 'Library', 'Caches', 'pip'), os.path.join(home, '.cache', 'pip'), os.path.join(local_app, 'pip', 'Cache')], 'Python wheel 下载缓存，安全可清'),
        ('uv 下载缓存', [os.path.join(home, '.cache', 'uv'), os.path.join(home, 'Library', 'Caches', 'uv'), os.path.join(local_app, 'uv', 'cache')], 'uv 包管理器缓存，安全可清'),
        ('Cargo 压缩包缓存', [os.path.join(home, '.cargo', 'registry', 'cache')], 'Rust crate 源码压缩包缓存，安全可清'),
        ('Homebrew 安装包缓存', [os.path.join(home, 'Library', 'Caches', 'Homebrew')], 'macOS brew 下载包缓存，安全可清'),
    ]

    for title, paths, reason in candidates:
        for path in paths:
            if not path or not os.path.isdir(path) or os.path.islink(path):
                continue
            real = os.path.realpath(path)
            if is_nested_or_seen(real):
                continue
            seen_dirs.add(real)
            sz = dir_bytes(real)
            if sz >= min_bytes:
                items.append(AuditItem(
                    '全局包缓存', f'{title} ({real})', sz, 'safe', reason,
                    action_kind='trash_dir', target=real,
                ))
    return items


def scan_docker() -> list[AuditItem]:
    if run_cmd(['docker', 'info'], timeout=8).returncode != 0:
        return []
    items: list[AuditItem] = []
    df_v = run_cmd(['docker', 'system', 'df', '-v'], timeout=15).stdout
    vol_sizes: dict[str, int] = {}
    in_vol = False
    for line in df_v.splitlines():
        if line.startswith('VOLUME NAME'):
            in_vol = True
            continue
        if in_vol:
            if not line.strip():
                break
            parts = line.split()
            if len(parts) >= 3:
                vol_sizes[parts[0]] = parse_docker_size(parts[2])

    for vol in run_cmd(['docker', 'volume', 'ls', '-q', '-f', 'dangling=true']).stdout.split():
        items.append(AuditItem(
            'Docker 闲置卷', vol[:18], vol_sizes.get(vol, 0), 'safe', '未挂载到任何容器（含已停止容器）',
            action_kind='docker_vol', target=vol,
        ))

    for line in run_cmd(['docker', 'system', 'df'], timeout=15).stdout.splitlines():
        if line.startswith('Build Cache'):
            parts = line.split()
            if len(parts) > 4:
                sz = parse_docker_size(parts[4])
                if sz >= 50 * 1024 * 1024:
                    items.append(AuditItem(
                        'Docker 构建缓存', 'Build Cache', sz, 'safe', '未活跃构建镜像层缓存',
                        action_kind='docker_cache', target='build-cache',
                    ))
    return items


def move_to_trash(path: str) -> tuple[bool, str]:
    """跨平台将文件或目录移入系统回收站 / 废纸篓（支持 TEST_TRASH_DIR 隔离沙盒测试）。"""
    if not os.path.exists(path):
        return False, '路径已不存在'
    test_trash = os.environ.get('DEV_AUDIT_TRASH_DIR')
    if test_trash:
        os.makedirs(test_trash, exist_ok=True)
        dest = os.path.join(test_trash, f'{os.path.basename(path)}-{int(datetime.now().timestamp())}')
        shutil.move(path, dest)
        return True, f'已移入测试回收区 {dest}'

    if sys.platform == 'darwin':
        env = dict(os.environ, DEV_AUDIT_TRASH_TARGET=os.path.abspath(path))
        res = run_cmd([
            'osascript', '-e',
            'tell application "Finder" to delete POSIX file (system attribute "DEV_AUDIT_TRASH_TARGET")',
        ], timeout=30, env=env)
        if res.returncode == 0:
            return True, '已移入 macOS 废纸篓'
        trash_dir = os.path.expanduser('~/.Trash')
        os.makedirs(trash_dir, exist_ok=True)
        dest = os.path.join(trash_dir, f'{os.path.basename(path)}-{datetime.now():%Y%m%d_%H%M%S}')
        shutil.move(path, dest)
        return True, f'已移入 ~/.Trash ({dest})'

    if sys.platform == 'win32':
        env = dict(os.environ, DEV_AUDIT_TRASH_TARGET=os.path.abspath(path))
        ps_script = (
            'Add-Type -AssemblyName Microsoft.VisualBasic; '
            '$p = $env:DEV_AUDIT_TRASH_TARGET; '
            'if (Test-Path -LiteralPath $p -PathType Container) { '
            '[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p, "OnlyErrorDialogs", "SendToRecycleBin") '
            '} else { '
            '[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p, "OnlyErrorDialogs", "SendToRecycleBin") '
            '}'
        )
        res = run_cmd(['powershell', '-NoProfile', '-Command', ps_script], timeout=30, env=env)
        if res.returncode == 0:
            return True, '已移入 Windows 回收站'
        return False, f'移入回收站失败: {res.stderr.strip()[:200]}'

    gio = run_cmd(['gio', 'trash', path], timeout=20)
    if gio.returncode == 0:
        return True, '已移入系统回收站'
    trash_files = os.path.expanduser('~/.local/share/Trash/files')
    os.makedirs(trash_files, exist_ok=True)
    dest = os.path.join(trash_files, f'{os.path.basename(path)}-{datetime.now():%Y%m%d_%H%M%S}')
    shutil.move(path, dest)
    return True, f'已移入 {trash_files}'


def verify_item_before_clean(item: AuditItem) -> tuple[bool, str]:
    """执行清理前按同一套规则做实时二次复核，不通过直接跳过。"""
    if item.action_kind == 'worktree':
        meta = item.meta or {}
        repo = meta.get('repo', '')
        branch = meta.get('branch')
        main_ref = meta.get('main_ref')
        if not (repo and os.path.isdir(item.target)):
            return False, '工作树目录已不存在'
        cwds, has_lsof = active_process_cwds()
        real_wt = os.path.realpath(item.target)
        if has_lsof and any(c == real_wt or c.startswith(real_wt + os.sep) for c in cwds):
            return False, '复核发现仍有进程占用该工作树'
        if run_cmd(['git', '-C', item.target, 'status', '--porcelain']).stdout.strip():
            return False, '复核发现新增未提交改动'
        if not (branch and main_ref and is_branch_merged(repo, branch, main_ref)):
            return False, '复核未能确认分支已合入主干'
        return True, ''

    if item.action_kind == 'trash_file':
        meta = item.meta or {}
        keep = meta.get('keep', '')
        expected_hash = meta.get('sha256', '')
        if not os.path.isfile(item.target) or not os.path.isfile(keep):
            return False, '源副本或保留副本已变动'
        if sha256_file(item.target) != expected_hash or sha256_file(keep) != expected_hash:
            return False, '文件 sha256 已变化，跳过'
        return True, ''

    if item.action_kind == 'trash_dir':
        if not os.path.isdir(item.target):
            return False, '缓存目录已不存在'
        return True, ''

    if item.action_kind == 'pnpm_prune':
        return bool(shutil.which('pnpm') and os.path.isdir(item.target)), '未找到 pnpm 或 store 目录'

    if item.action_kind == 'docker_vol':
        dangling = run_cmd(['docker', 'volume', 'ls', '-q', '-f', 'dangling=true']).stdout.split()
        if item.target not in dangling:
            return False, '该卷已不再处于闲置状态'
        return True, ''

    if item.action_kind == 'docker_cache':
        return run_cmd(['docker', 'info'], timeout=8).returncode == 0, 'Docker 未运行'

    return False, '不支持清理的操作类型'


def execute_single_clean(item: AuditItem) -> tuple[bool, str]:
    if item.action_kind == 'worktree':
        repo = (item.meta or {}).get('repo', '')
        res = run_cmd(['git', '-C', repo, 'worktree', 'remove', item.target], timeout=60)
        if res.returncode != 0:
            return False, f'git worktree remove 失败: {res.stderr.strip()[:200]}'
        run_cmd(['git', '-C', repo, 'worktree', 'prune'], timeout=20)
        return True, '已安全移出 Git 工作树'

    if item.action_kind in ('trash_file', 'trash_dir'):
        return move_to_trash(item.target)

    if item.action_kind == 'pnpm_prune':
        res = run_cmd(['pnpm', 'store', 'prune'], timeout=120)
        return (res.returncode == 0), (res.stdout.strip().splitlines()[-1] if res.returncode == 0 and res.stdout.strip() else '已执行 pnpm store prune' if res.returncode == 0 else res.stderr.strip()[:200])

    if item.action_kind == 'docker_vol':
        res = run_cmd(['docker', 'volume', 'rm', item.target], timeout=30)
        return (res.returncode == 0), ('已移除闲置 Docker 卷' if res.returncode == 0 else res.stderr.strip()[:200])

    if item.action_kind == 'docker_cache':
        res = run_cmd(['docker', 'builder', 'prune', '-f'], timeout=60)
        return (res.returncode == 0), ('已清理 Docker 构建缓存' if res.returncode == 0 else res.stderr.strip()[:200])

    return False, '未知操作类型'


def parse_selection(raw: str, total: int) -> list[int]:
    text = raw.strip().lower()
    if not text:
        return []
    if text in ('all', 'a', '*'):
        return list(range(1, total + 1))
    picked: set[int] = set()
    for part in text.replace('，', ',').split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            s, e = part.split('-', 1)
            if s.isdigit() and e.isdigit():
                for idx in range(int(s), int(e) + 1):
                    if 1 <= idx <= total:
                        picked.add(idx)
        elif part.isdigit():
            idx = int(part)
            if 1 <= idx <= total:
                picked.add(idx)
    return sorted(picked)


def run_interactive_clean(safe_items: list[AuditItem], auto_yes: bool = False):
    if not safe_items:
        print('\n当前没有需要清理的安全项。')
        return
    if auto_yes:
        selected_indices = list(range(1, len(safe_items) + 1))
    else:
        print('\n--- 进入安全清理确认（默认只读，需手动选号）---')
        raw = input('请输入要清理的 [1. 可安全清理建议] 编号（如 1,3 或 1-3，输入 all 全选，直接回车取消）：')
        selected_indices = parse_selection(raw, len(safe_items))
        if not selected_indices:
            print('已取消清理，未做任何修改。')
            return

    logs = []
    freed_total = 0
    for idx in selected_indices:
        item = safe_items[idx - 1]
        ok, reason = verify_item_before_clean(item)
        if not ok:
            msg = f'[跳过] #{idx} {item.title}：{reason}'
            print(msg)
            logs.append(msg)
            continue
        done, detail = execute_single_clean(item)
        if done:
            freed_total += item.bytes_est
            msg = f'[已清理] #{idx} {item.title} ({human_size(item.bytes_est)}) -> {detail}'
        else:
            msg = f'[失败] #{idx} {item.title} -> {detail}'
        print(msg)
        logs.append(msg)

    log_dir = os.path.expanduser('~/.dev-disk-audit-logs')
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f'cleanup-{datetime.now():%Y%m%d_%H%M%S}.log')
    with open(log_file, 'w', encoding='utf-8') as f:
        f.write('\n'.join(logs) + f'\n估算释放：{human_size(freed_total)}\n')
    print(f'\n本次估算释放：{human_size(freed_total)}（明细日志已写入 {log_file}）')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--projects', nargs='*', default=None, help='指定代码仓库父目录（不传时自动探测常见代码目录）')
    parser.add_argument('--downloads', default=os.path.expanduser('~/Downloads'), help='下载目录（默认 ~/Downloads）')
    parser.add_argument('--archive', default='', help='可选归档目录（比对与归档盘一致的冗余下载）')
    parser.add_argument('--fetch', action='store_true', help='扫描前先 git fetch 拉取远端主干（默认仅读本地缓存，避免断网阻塞）')
    parser.add_argument('--clean', '--apply', action='store_true', dest='clean', help='开启交互式安全清理（复核后移入系统回收站/废纸篓）')
    parser.add_argument('--yes', action='store_true', help='仅配合 --clean 使用：跳过编号输入直接清理所有可安全项（仍会逐项二次复核）')
    args = parser.parse_args()

    usage = shutil.disk_usage(os.path.expanduser('~'))
    used_pct = (usage.used / usage.total * 100) if usage.total else 0
    print('=== 开发机硬盘全平台体检报告（macOS / Windows / Linux 通用） ===')
    print(f'当前可用空间：{human_size(usage.free)} / 总计 {human_size(usage.total)}（已用 {used_pct:.1f}%）\n')

    all_items = (
        scan_projects(args.projects or [], fetch=args.fetch)
        + scan_pkg_caches()
        + scan_downloads(os.path.expanduser(args.downloads), os.path.expanduser(args.archive))
        + scan_docker()
    )

    safe = [i for i in all_items if i.status == 'safe']
    locked = [i for i in all_items if i.status == 'locked']
    info = [i for i in all_items if i.status == 'info']

    print(f'[1. 可安全清理建议] 共 {len(safe)} 项，估算可释放 {human_size(sum(i.bytes_est for i in safe))}')
    for idx, i in enumerate(safe, 1):
        print(f'  [{idx}] ✓ [{i.category}] {i.title} ({human_size(i.bytes_est)}) -> {i.reason}')

    print(f'\n[2. 自动锁定保护（绝不触碰）] 共 {len(locked)} 项')
    for i in locked:
        print(f'  🔒 [{i.category}] {i.title} ({human_size(i.bytes_est)}) -> {i.reason}')

    if info:
        print(f'\n[3. 老项目依赖/构建缓存提示] 共 {len(info)} 项（需人工判断后移入回收站）')
        for i in info:
            print(f'  ℹ [{i.category}] {i.title} ({human_size(i.bytes_est)}) -> {i.reason}')

    if args.clean:
        run_interactive_clean(safe, auto_yes=args.yes)
    else:
        print('\n提示：当前为纯只读体检，未改动任何文件。如需按编号安全清理 [1] 中项目，请加参数 --clean 运行。')


if __name__ == '__main__':
    main()

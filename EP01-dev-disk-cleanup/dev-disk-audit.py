#!/usr/bin/env python3
"""开发机磁盘全平台只读体检脚本（macOS / Windows / Linux 通用，只出报告不删任何文件）。

覆盖四大空间刺客：
1. 多开 Git worktree 与长期闲置的大依赖/构建缓存（node_modules / target / .next / .venv）
2. Docker 未挂载闲置卷与构建缓存（Build Cache）
3. 下载目录内部重复副本（如 `xxx (1).zip`）及与归档区 sha256 一致的冗余文件
4. 跨平台进程占用检查（macOS/Linux 自动跑 lsof；未合并或占用目录一律标为锁定保护）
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


CACHE_DIR_NAMES = {'node_modules', '.next', 'target', '.venv', 'dist', 'build', '__pycache__'}
UNITS = {'B': 1, 'kB': 1000, 'KB': 1000, 'MB': 1000 ** 2, 'GB': 1000 ** 3, 'TB': 1000 ** 4}


def run_cmd(cmd, cwd=None, timeout=20):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors='replace', timeout=timeout)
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


def scan_projects(projects_root: str) -> list[AuditItem]:
    if not projects_root or not os.path.isdir(projects_root):
        return []
    cwds, has_lsof = active_process_cwds()
    items: list[AuditItem] = []

    for name in sorted(os.listdir(projects_root)):
        repo = os.path.join(projects_root, name)
        if not os.path.isdir(repo):
            continue

        if os.path.isdir(os.path.join(repo, '.git')):
            main_ref = None
            for candidate in ('origin/main', 'origin/master', 'main', 'master'):
                if run_cmd(['git', '-C', repo, 'rev-parse', '--verify', '-q', candidate]).returncode == 0:
                    main_ref = candidate
                    break
            if main_ref:
                wt_raw = run_cmd(['git', '-C', repo, 'worktree', 'list', '--porcelain']).stdout
                entries, cur = [], None
                for line in wt_raw.splitlines() + ['']:
                    key, _, val = line.partition(' ')
                    if key == 'worktree':
                        cur = {'path': val, 'branch': None, 'locked': False}
                    elif cur is None:
                        continue
                    elif key == 'branch':
                        cur['branch'] = val.removeprefix('refs/heads/')
                    elif key == 'locked':
                        cur['locked'] = True
                    elif not line:
                        entries.append(cur)
                        cur = None

                for idx, wt in enumerate(entries):
                    if idx == 0:
                        continue
                    wt_path = wt['path']
                    branch = wt['branch'] or '(detached)'
                    size = dir_bytes(wt_path) if os.path.isdir(wt_path) else 0
                    real_wt = os.path.realpath(wt_path) if os.path.exists(wt_path) else wt_path
                    in_use = has_lsof and any(c == real_wt or c.startswith(real_wt + os.sep) for c in cwds)
                    dirty = bool(run_cmd(['git', '-C', wt_path, 'status', '--porcelain']).stdout.strip())
                    merged = bool(
                        wt['branch']
                        and run_cmd(['git', '-C', repo, 'merge-base', '--is-ancestor', wt['branch'], main_ref]).returncode == 0
                    )
                    if wt['locked']:
                        items.append(AuditItem('Git 工作树', f'{name} · {branch}', size, 'locked', '已加 git lock，跳过'))
                    elif in_use:
                        items.append(AuditItem('Git 工作树', f'{name} · {branch}', size, 'locked', '进程正在占用目录，跳过'))
                    elif dirty:
                        items.append(AuditItem('Git 工作树', f'{name} · {branch}', size, 'locked', '存在未提交改动，跳过'))
                    elif not merged:
                        items.append(AuditItem('Git 工作树', f'{name} · {branch}', size, 'locked', f'尚未合入 {main_ref}，跳过'))
                    else:
                        note = f'已合入 {main_ref} 且零未提交改动'
                        if not has_lsof:
                            note += '（当前平台未跑 lsof，移出前请先关占用窗口）'
                        items.append(AuditItem('Git 工作树', f'{name} · {branch}', size, 'safe', note))

        # 扫描长期闲置的依赖/构建目录（超过 200MB 即提醒）
        for entry in sorted(os.listdir(repo)):
            if entry in CACHE_DIR_NAMES:
                full = os.path.join(repo, entry)
                if os.path.isdir(full) and not os.path.islink(full):
                    sz = dir_bytes(full)
                    if sz >= 200 * 1024 * 1024:
                        age_days = max(0, int((datetime.now().timestamp() - os.path.getmtime(repo)) // 86400))
                        items.append(AuditItem('重型构建缓存', f'{name}/{entry}', sz, 'info', f'目录最近修改于 {age_days} 天前，可按需重装'))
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

    # 1. 下载目录内部重复（同大小同 sha256）
    by_size: dict[int, list[str]] = {}
    for root, _, names in os.walk(downloads_dir):
        for n in names:
            if n in ('.DS_Store', 'Thumbs.db'):
                continue
            p = os.path.join(root, n)
            if os.path.isfile(p) and not os.path.islink(p):
                sz = os.path.getsize(p)
                if sz >= 1024 * 1024:  # 1MB 以上才核查哈希避免耗时
                    by_size.setdefault(sz, []).append(p)

    seen_hashes: dict[str, str] = {}
    digest_cache: dict[str, str] = {}

    def digest(p: str) -> str:
        if p not in digest_cache:
            digest_cache[p] = sha256_file(p)
        return digest_cache[p]

    for sz, paths in sorted(by_size.items()):
        if len(paths) < 2:
            continue
        for p in sorted(paths, key=lambda x: (len(os.path.basename(x)), os.path.getmtime(x))):
            h = digest(p)
            if h in seen_hashes:
                rel = os.path.relpath(p, downloads_dir)
                keep = os.path.relpath(seen_hashes[h], downloads_dir)
                items.append(AuditItem('下载重复包', rel, sz, 'safe', f'与同目录「{keep}」sha256 一致（建议移入回收站）'))
            else:
                seen_hashes[h] = p

    # 2. 若传了归档目录，额外比对已归档副本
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
                if not (os.path.isfile(p) and not os.path.islink(p)):
                    continue
                sz = os.path.getsize(p)
                if sz in arch_by_size and any(digest(c) == digest(p) for c in arch_by_size[sz]):
                    rel = os.path.relpath(p, downloads_dir)
                    items.append(AuditItem('已归档下载件', rel, sz, 'safe', '归档目录存在 sha256 一致副本'))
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
        items.append(AuditItem('Docker 闲置卷', vol[:18], vol_sizes.get(vol, 0), 'safe', '未挂载到任何容器'))

    for line in run_cmd(['docker', 'system', 'df'], timeout=15).stdout.splitlines():
        if line.startswith('Build Cache'):
            parts = line.split()
            if len(parts) > 4:
                sz = parse_docker_size(parts[4])
                if sz > 0:
                    items.append(AuditItem('Docker 构建缓存', 'Build Cache', sz, 'safe', '可用 docker builder prune 释放'))
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--projects', default='', help='代码仓库父目录（用于扫描 Git worktree 与大构建目录）')
    parser.add_argument('--downloads', default=os.path.expanduser('~/Downloads'), help='下载目录（默认 ~/Downloads）')
    parser.add_argument('--archive', default='', help='可选归档目录（用于比对已归档副本）')
    args = parser.parse_args()

    usage = shutil.disk_usage(os.path.expanduser('~'))
    used_pct = (usage.used / usage.total * 100) if usage.total else 0
    print('=== 开发机硬盘只读体检报告（macOS / Windows / Linux 通用） ===')
    print(f'当前可用空间：{human_size(usage.free)} / 总计 {human_size(usage.total)}（已用 {used_pct:.1f}%）\n')

    all_items = (
        scan_projects(os.path.expanduser(args.projects))
        + scan_downloads(os.path.expanduser(args.downloads), os.path.expanduser(args.archive))
        + scan_docker()
    )

    safe = [i for i in all_items if i.status == 'safe']
    locked = [i for i in all_items if i.status == 'locked']
    info = [i for i in all_items if i.status == 'info']

    print(f'[1. 可安全清理建议] 共 {len(safe)} 项，可释放 {human_size(sum(i.bytes_est for i in safe))}')
    for i in safe:
        print(f'  ✓ [{i.category}] {i.title} ({human_size(i.bytes_est)}) -> {i.reason}')

    print(f'\n[2. 自动锁定保护（不建议触碰）] 共 {len(locked)} 项')
    for i in locked:
        print(f'  🔒 [{i.category}] {i.title} ({human_size(i.bytes_est)}) -> {i.reason}')

    if info:
        print(f'\n[3. 重型依赖与构建目录提示] 共 {len(info)} 项（按需手动重装清理）')
        for i in info:
            print(f'  ℹ [{i.category}] {i.title} ({human_size(i.bytes_est)}) -> {i.reason}')

    print('\n提示：本脚本全程只读。清理文件优先移入系统回收站/废纸篓；Git 工作树请用 git worktree remove。')


if __name__ == '__main__':
    main()

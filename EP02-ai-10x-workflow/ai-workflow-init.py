#!/usr/bin/env python3
"""
ai-workflow-init.py —— AI 进阶 7 招工程化脚手架（全平台零依赖）
对应抖音 @_liubao EP02：用 AI 还在一个大窗口硬聊？这 7 招拉开 10 倍效率差距。

功能（默认只读体检，不写任何文件）：
1. 检查当前项目是否具备防越聊越崩的 4 个硬设施：
   - 精简高信噪比规则文件（AGENTS.md / CLAUDE.md）
   - 契约模板（docs/specs/spec-template.md）
   - 渐进式披露技能包（.devin/skills/ 或 .agents/skills/）
   - Git 本地密钥防误推门禁（pre-commit）
2. 跨平台只读扫雷当前工作区（--scan-secrets）或 Git 暂存区（--staged）是否混入 API Key / 私钥 / 连接串。
3. 显式传入 --init 才安全生成上述通用模板（绝不盲目覆盖已有文件；原有文件自动跳过，加 --force 会先备份）。
4. 显式传入 --install-hook 才在本仓库安装防密钥泄密 pre-commit 门禁（已有钩子则拒绝覆盖并提示）。

适用平台：macOS / Windows / Linux（仅使用 Python 3.8+ 标准库，无需 pip install）。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple


SKIP_DIRS = {
    ".git",
    "node_modules",
    "target",
    ".venv",
    "venv",
    "dist",
    "build",
    ".next",
    "__pycache__",
    ".turbo",
    ".cache",
}

TEXT_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".env", ".sh", ".bash", ".zsh", ".ps1",
    ".md", ".txt", ".go", ".rs", ".java", ".kt", ".swift", ".sql", ".xml", ".html",
}

SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("OpenAI / 通用 sk- 密钥", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("Anthropic API Key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitLab PAT", re.compile(r"\bglpat-[A-Za-z0-9_-]{18,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("阿里云 AccessKey", re.compile(r"\bLTAI[A-Za-z0-9]{12,24}\b")),
    ("私钥内容头", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("含密码的数据库连接串", re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:[^@\s]{4,}@[^\s/]+")),
]

PLACEHOLDER_HINTS = (
    "xxxx", "example", "sample", "placeholder", "your_", "your-", "dummy",
    "changeme", "replace_me", "<key>", "<token>", "<secret>", "test_key", "fake",
)


AGENTS_TEMPLATE = """# 项目 AI 协作规则（精简高信噪比模板）

> 控制在 80 行以内，节省上下文注意力预算；长细节放到 `docs/specs/` 按需读取。

## 1. 上下文与任务边界
- 单一会话只做一件事；完成一个独立模块后主动开启新会话或带焦点压缩，不拖着长历史继续改代码。
- 大范围排查（搜目录、读长日志）先派独立子代理探索，主会话只接收提炼后的精确结论。

## 2. 先签合同再动手（Spec-Driven）
- 涉及 3 个以上文件或非平凡需求时，先基于 `docs/specs/spec-template.md` 列出目标、**明确不做清单**与验证命令，确认后再改代码。
- 不做“顺手重构”与无关改动；发现原假设不成立时先停下来说明依据。

## 3. 确定性门禁与红队自查（严禁凭记忆猜“已完成”）
- 每次修改必须运行与范围匹配的构建、类型检查或单测，看到真实退出码为 0 才能汇报通过。
- 禁止写死或提交真实密钥、连接串、内网主机名或测试账号密码；示例配置统一用占位符。
- 收尾回答前换视角做一次红队挑刺：至少指出 1 个可能被漏掉的边界条件或未验证风险。
"""


SPEC_TEMPLATE = """# 功能契约模板（Spec Template）

- **任务目标**：<用 1～2 句话讲清要解决什么问题，不谈过程废话>
- **影响范围**：<明确涉及的文件或模块>
- **明确不做（Anti-Goals）**：
  - 不改动与本次目标无关的历史逻辑；
  - 不引入未经确认的新第三方依赖。
- **验收命令（机器可校验）**：
  ```bash
  # 示例：npm run typecheck && npm test
  ```
- **被否决的备选方案与原因**：
  - <备选 A> → 否决原因：<如复杂度过高 / 破坏兼容性>
- **未验证风险记录**：
  - <留给人工或真机环境最终确认的项>
"""


RED_TEAM_SKILL_TEMPLATE = """---
name: red-team-review
description: 每次改完代码准备汇报完成前按需加载，强制从攻击者、普通用户与维护者三个视角做红队挑刺，消灭 AI 报喜不报忧与漏测盲区。
---

# 红队自我挑刺检查表

汇报完成前，按以下 3 个维度真实查一遍 diff（不要口头走过场）：

1. **使用者视角**：错误提示用户看得懂吗？空输入、超长输入、网络超时、路径带空格会直接崩溃吗？
2. **攻击者 / 安全视角**：有没有把真实密钥、个人路径、调试后门顺手写进代码？外部输入拼命令行或 SQL 前有没有做参数化？
3. **维护者视角**：写完后有没有真实执行对应的单测、lint 或启动实测？还是只改完文件就宣称“已修复”？

要求：凡是没真跑验证过的边缘环境（如跨平台物理机、生产高并发），必须单列「未验证事项」，严禁含糊带过。
"""


HOOK_MARKER = "# managed-by: ai-workflow-init secret-guard"

PRE_COMMIT_TEMPLATE = f"""#!/usr/bin/env python3
{HOOK_MARKER}
\"\"\"提交前自动拦截图染到 Git 暂存区的高危密钥与私钥。\"\"\"
import re
import subprocess
import sys

PATTERNS = [
    ("OpenAI/通用 sk- 密钥", re.compile(r"\\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{{20,}}\\b")),
    ("Anthropic API Key", re.compile(r"\\bsk-ant-[A-Za-z0-9_-]{{20,}}\\b")),
    ("GitHub Token", re.compile(r"\\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{{20,}}\\b")),
    ("GitLab PAT", re.compile(r"\\bglpat-[A-Za-z0-9_-]{{18,}}\\b")),
    ("AWS Access Key", re.compile(r"\\bAKIA[0-9A-Z]{{16}}\\b")),
    ("阿里云 AccessKey", re.compile(r"\\bLTAI[A-Za-z0-9]{{12,24}}\\b")),
    ("私钥内容头", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("含密码数据库连接串", re.compile(r"\\b(?:postgres(?:ql)?|mysql|mongodb(?:\\+srv)?|redis)://[^:\\s/]+:[^@\\s]{{4,}}@[^\\s/]+")),
]
PLACEHOLDERS = ("xxxx", "example", "sample", "placeholder", "your_", "your-", "dummy", "changeme", "<key>", "<token>", "test_key", "fake")

def main() -> int:
    proc = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--no-color"],
        capture_output=True, text=True, errors="replace"
    )
    if proc.returncode != 0:
        return 0
    current_file = "<unknown>"
    hits = []
    for raw in proc.stdout.splitlines():
        if raw.startswith("+++ b/"):
            current_file = raw[6:]
            continue
        if not raw.startswith("+") or raw.startswith("+++"):
            continue
        line = raw[1:]
        low = line.lower()
        if any(h in low for h in PLACEHOLDERS):
            continue
        for name, pat in PATTERNS:
            m = pat.search(line)
            if m:
                snippet = m.group(0)
                masked = snippet[:8] + "..." + snippet[-4:] if len(snippet) > 14 else "***"
                hits.append((current_file, name, masked))
    if hits:
        print("\\n[pre-commit 拦截] 检测到疑似真实密钥/连接串，已阻止提交：", file=sys.stderr)
        for f, kind, masked in hits:
            print(f"  - {{f}} | {{kind}} | {{masked}}", file=sys.stderr)
        print("\\n处理方式：请移除密钥改用环境变量或占位符。如确认为无害测试假值，请改名含 example/fake 后重试。\\n", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
"""


def looks_like_placeholder(line: str) -> bool:
    low = line.lower()
    return any(h in low for h in PLACEHOLDER_HINTS)


def mask_secret(token: str) -> str:
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


def find_git_root(start: Path) -> Optional[Path]:
    proc = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip())
    return None


def scan_staged_secrets(project_dir: Path) -> List[Tuple[str, int, str, str]]:
    proc = subprocess.run(
        ["git", "-C", str(project_dir), "diff", "--cached", "--unified=0", "--no-color"],
        capture_output=True,
        text=True,
        errors="replace",
    )
    if proc.returncode != 0:
        return []
    hits: List[Tuple[str, int, str, str]] = []
    cur_file = "<staged>"
    cur_line = 0
    for raw in proc.stdout.splitlines():
        if raw.startswith("+++ b/"):
            cur_file = raw[6:]
            continue
        if raw.startswith("@@ "):
            m = re.search(r"\+(\d+)", raw)
            if m:
                cur_line = int(m.group(1))
            continue
        if not raw.startswith("+") or raw.startswith("+++"):
            continue
        line = raw[1:]
        if not looks_like_placeholder(line):
            for kind, pat in SECRET_PATTERNS:
                m = pat.search(line)
                if m:
                    hits.append((cur_file, cur_line, kind, mask_secret(m.group(0))))
        cur_line += 1
    return hits


def scan_workspace_secrets(project_dir: Path) -> List[Tuple[str, int, str, str]]:
    hits: List[Tuple[str, int, str, str]] = []
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in files:
            fpath = Path(root) / fname
            if fname.startswith(".env") or fpath.suffix.lower() in TEXT_EXTS:
                try:
                    if fpath.stat().st_size > 1024 * 1024:
                        continue
                    text = fpath.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for idx, line in enumerate(text.splitlines(), 1):
                    if looks_like_placeholder(line):
                        continue
                    for kind, pat in SECRET_PATTERNS:
                        m = pat.search(line)
                        if m:
                            rel = str(fpath.relative_to(project_dir))
                            hits.append((rel, idx, kind, mask_secret(m.group(0))))
                            break
    return hits


def audit_project(project_dir: Path, include_secrets: bool = True) -> Dict[str, object]:
    rules_candidates = ["AGENTS.md", "CLAUDE.md", ".cursorrules"]
    found_rules: List[Tuple[str, int]] = []
    for name in rules_candidates:
        p = project_dir / name
        if p.is_file():
            try:
                lines = len(p.read_text(encoding="utf-8", errors="ignore").splitlines())
            except OSError:
                lines = 0
            found_rules.append((name, lines))

    has_specs = any((project_dir / rel).exists() for rel in ("docs/specs", "docs/superpowers/specs", "specs"))
    has_skills = any((project_dir / rel).exists() for rel in (".devin/skills", ".agents/skills", ".claude/skills"))
    git_root = find_git_root(project_dir)
    has_hook = False
    if git_root:
        hook = git_root / ".git" / "hooks" / "pre-commit"
        has_hook = hook.is_file()

    secrets = scan_workspace_secrets(project_dir) if include_secrets else []

    score = 0
    if found_rules:
        score += 30
        if all(ln <= 250 for _, ln in found_rules):
            score += 10
    if has_specs:
        score += 20
    if has_skills:
        score += 20
    if has_hook:
        score += 20

    return {
        "project_dir": str(project_dir),
        "found_rules": found_rules,
        "has_specs": has_specs,
        "has_skills": has_skills,
        "git_root": str(git_root) if git_root else None,
        "has_hook": has_hook,
        "secrets": secrets,
        "score": score,
    }


def write_safely(target: Path, content: str, force: bool, dry_run: bool) -> str:
    if target.exists():
        if not force:
            return f"跳过（已存在，未覆盖）: {target}"
        if not dry_run:
            stamp = datetime.now().strftime("%Y%m%d%H%M%S")
            backup = target.with_name(f"{target.name}.bak-{stamp}")
            shutil.copy2(target, backup)
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    action = "将写入" if dry_run else "已写入"
    return f"{action}: {target}"


def install_pre_commit(git_root: Path, force: bool, dry_run: bool) -> str:
    hook = git_root / ".git" / "hooks" / "pre-commit"
    if hook.exists():
        existing = hook.read_text(encoding="utf-8", errors="ignore")
        if HOOK_MARKER in existing and not force:
            return f"跳过（本防线已安装）: {hook}"
        if not force:
            return f"跳过（检测到已有自定义 pre-commit，为免覆盖未修改，可手动合并或加 --force 备份替换）: {hook}"
        if not dry_run:
            stamp = datetime.now().strftime("%Y%m%d%H%M%S")
            shutil.copy2(hook, hook.with_name(f"pre-commit.bak-{stamp}"))
    if not dry_run:
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(PRE_COMMIT_TEMPLATE, encoding="utf-8")
        mode = hook.stat().st_mode
        hook.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    action = "将安装" if dry_run else "已安装"
    return f"{action} Git 防泄密钩子: {hook}"


def print_audit(report: Dict[str, object]) -> None:
    print(f"\n=== AI 工程化工作流只读体检报告 ===")
    print(f"目标目录：{report['project_dir']}")
    print(f"工程化完备度评分：{report['score']} / 100\n")

    rules: List[Tuple[str, int]] = report["found_rules"]  # type: ignore[assignment]
    if rules:
        for name, lines in rules:
            warn = "（偏长，建议控制在 150 行内防挤占上下文）" if lines > 250 else "（精简适中）"
            print(f"  [✓] 规则文件 {name}：{lines} 行 {warn}")
    else:
        print("  [✗] 缺少精简规则文件（AGENTS.md / CLAUDE.md）—— AI 每次都在盲猜项目规范")

    print(f"  [{'✓' if report['has_specs'] else '✗'}] 契约目录 docs/specs/（先签合同再改代码）")
    print(f"  [{'✓' if report['has_skills'] else '✗'}] 技能包目录 .devin/skills/ 或 .agents/skills/（按需加载省上下文）")

    if report["git_root"]:
        print(f"  [{'✓' if report['has_hook'] else '✗'}] Git pre-commit 密钥防误推门禁")
    else:
        print("  [-] 当前目录非 Git 仓库，跳过 Git 钩子检查")

    secrets: List[Tuple[str, int, str, str]] = report["secrets"]  # type: ignore[assignment]
    if secrets:
        print(f"\n[!] 工作区扫描发现 {len(secrets)} 处疑似真实密钥/连接串（仅提示位置与脱敏片段）：")
        for rel, ln, kind, masked in secrets[:20]:
            print(f"  - {rel}:{ln} | {kind} | {masked}")
        if len(secrets) > 20:
            print(f"  ... 其余 {len(secrets) - 20} 条已省略")
    else:
        print("\n[✓] 工作区常见高危密钥/私钥只读扫描未见明显异常。")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="AI 进阶 7 招工程化脚手架（默认只读体检，加 --init 初始化模板）"
    )
    parser.add_argument("--dir", default=".", help="目标项目目录（默认当前目录）")
    parser.add_argument("--scan-secrets", action="store_true", help="仅做工作区密钥防泄露只读扫描")
    parser.add_argument("--staged", action="store_true", help="配合 --scan-secrets 只扫 Git 暂存区改动")
    parser.add_argument("--init", action="store_true", help="写入精简 AGENTS.md、Spec 模板与红队自查 Skill")
    parser.add_argument("--install-hook", action="store_true", help="安装 Git pre-commit 防泄密门禁")
    parser.add_argument("--force", action="store_true", help="覆盖已有模板/钩子（覆盖前自动生成 .bak 备份）")
    args = parser.parse_args()

    target = Path(args.dir).expanduser().resolve()
    if not target.is_dir():
        print(f"错误：目录不存在 -> {target}", file=sys.stderr)
        return 2

    if args.scan_secrets:
        hits = scan_staged_secrets(target) if args.staged else scan_workspace_secrets(target)
        scope = "Git 暂存区" if args.staged else "工作区源码"
        if hits:
            print(f"[!] 在 {scope} 发现 {len(hits)} 处疑似密钥泄露：")
            for rel, ln, kind, masked in hits:
                print(f"  - {rel}:{ln} | {kind} | {masked}")
            return 1
        print(f"[✓] {scope}密钥安全扫描通过，未发现疑似泄露。")
        return 0

    report = audit_project(target, include_secrets=True)
    print_audit(report)

    if not args.init and not args.install_hook:
        print("\n提示：当前为纯只读体检，未写入任何文件。")
        print("如需一键落地通用模板与本地防泄密钩子，请运行：")
        print(f"  python3 {Path(__file__).name} --dir \"{target}\" --init --install-hook")
        return 0

    print("\n=== 开始安全初始化（已有文件默认跳过不覆盖）===")
    if args.init:
        print(" ", write_safely(target / "AGENTS.md", AGENTS_TEMPLATE, args.force, dry_run=False))
        print(" ", write_safely(target / "docs" / "specs" / "spec-template.md", SPEC_TEMPLATE, args.force, dry_run=False))
        print(" ", write_safely(target / ".devin" / "skills" / "red-team-review" / "SKILL.md", RED_TEAM_SKILL_TEMPLATE, args.force, dry_run=False))

    if args.install_hook:
        git_root = find_git_root(target)
        if not git_root:
            print("  [跳过] 目标目录不在 Git 仓库内，无法安装 pre-commit 钩子。")
        else:
            print(" ", install_pre_commit(git_root, args.force, dry_run=False))

    return 0


if __name__ == "__main__":
    sys.exit(main())

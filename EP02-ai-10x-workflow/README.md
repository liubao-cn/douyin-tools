# EP02：用 AI 还在一个窗口硬聊？这 7 招工程化用法直接拉开 10 倍效率差距

对应抖音 **`@_liubao`** 第 2 期视频配套开源工具与实战模板。

很多同学每天用 AI（ChatGPT / Claude / Cursor / DeepSeek / Codex）还是停留在「一个窗口从早聊到晚」：上下文越堆越满、AI 越聊越健忘、改 A 删 B、顺手把真密钥推出去，或者天天烧额度让大模型重复干苦力。

本目录下的 **`ai-workflow-init.py`** 是全平台、纯 Python 标准库编写的**只读体检 + 工程化模板初始化脚手架**：
- **默认纯只读运行**：3 秒扫出你的项目还缺哪些护栏、以及工作区有没有误放真密钥；
- **加上 `--init --install-hook`**：一键在项目落地精简 `AGENTS.md`、先签合同再动手的 `spec-template.md`、按需加载的红队挑刺 `SKILL.md`、以及防推密钥的本地 `git pre-commit` 钩子。

---

## 一、免安装一键体检（macOS / Windows / Linux 通用）

> 提示：仅使用 Python 3.8+ 内置标准库，无需 `pip install`，**不带 `--init` 时不会写入任何文件**。

### macOS / Linux 终端

```bash
curl -fsSL https://raw.githubusercontent.com/liubao-cn/douyin-tools/main/EP02-ai-10x-workflow/ai-workflow-init.py -o ai-workflow-init.py
python3 ai-workflow-init.py --dir .
```

### Windows PowerShell

```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/liubao-cn/douyin-tools/main/EP02-ai-10x-workflow/ai-workflow-init.py" -OutFile "ai-workflow-init.py"
python ai-workflow-init.py --dir .
```

---

## 二、一键初始化工程化模板 + 防泄密门禁

确认体检报告后，按需把模板与本地提交拦截钩子落进项目（**已有文件默认跳过，绝不盲目覆盖**）：

```bash
# 生成 AGENTS.md + docs/specs/spec-template.md + red-team-review SKILL.md，并安装 Git pre-commit 密钥拦截
python3 ai-workflow-init.py --dir . --init --install-hook

# 仅做 Git 暂存区高危密钥扫描
python3 ai-workflow-init.py --dir . --scan-secrets --staged
```

---

## 三、7 招前沿 AI 工作流速查

1. **管住注意力预算（Context Engineering）**：规则文档控制在百行内；每完成一件事新开窗或带焦点压缩；脏排查外包给子代理隔离。
2. **先签合同再改代码（Spec-Driven）**：写明目标、**明确不做清单（Anti-Goals）**和可运行验收命令，签完再动手。
3. **用硬门禁替代口头叮嘱（Hooks）**：把防密钥泄露、类型检查与测试卡进本地 Hook，不靠“求 AI 注意点”。
4. **用 Skills 渐进式披露**：高频套路写进独立 `SKILL.md`，平时只暴露触发摘要，用到时再读取，省出大量上下文。
5. **Worktree 并行派工**：独立任务开独立分支目录并行干，互不踩代码。
6. **强制红队挑刺 & 先写必败测试**：先复现失败测试再修复；换「使用者/攻击者/维护者」视角自查，防止 AI 报喜不报忧。
7. **用 AI 一次性造工具**：高频重复杂活（清洗、检查、改名）直接让 AI 写零依赖确定性本地脚本，以后毫秒级白跑，不再天天烧额度。

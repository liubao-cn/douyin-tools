# EP01：电脑硬盘总爆红？开发机全平台安全体检与清理工具

> 对应抖音 `@_liubao` 视频：《电脑硬盘总爆红？清理管家只扫几百兆的真正原因》
> 适用平台：**Windows / macOS / Linux 通用**（纯 Python 3 标准库，无需 `pip install` 任何第三方依赖）。

---

## 方式一：不想下脚本，直接复制一行命令先摸底

打开终端（Windows 打开 PowerShell，Mac 打开“终端”），把示例目录路径换成你自己的代码目录（全程只读，不删任何文件）：

### macOS / Linux（排查超大依赖目录 + Docker 占用）

```bash
# 1. 找出代码目录里最占空间的 node_modules / target / .venv（前 15 个）
find ~/Projects -maxdepth 3 -type d \( -name node_modules -o -name target -o -name .venv -o -name .next \) -exec du -sh {} + 2>/dev/null | sort -hr | head -n 15

# 2. 一眼看清 Docker 镜像、容器、本地卷和构建缓存谁在吃空间
docker system df
```

### Windows PowerShell（排查大依赖目录 + Docker 占用）

```powershell
# 1. 统计代码目录下各个 node_modules / target / .venv 的占用大小（单位 MB）
Get-ChildItem -Path D:\Projects -Directory -Recurse -Depth 3 -Include node_modules,target,.venv,.next -ErrorAction SilentlyContinue |
  ForEach-Object { [PSCustomObject]@{ Path = $_.FullName; MB = [math]::Round((Get-ChildItem $_.FullName -Recurse -File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum / 1MB, 1) } } |
  Sort-Object MB -Descending | Format-Table -AutoSize

# 2. 查看 Docker 占用
docker system df
```

---

## 方式二：全平台安全体检与交互式清理脚本 `dev-disk-audit.py`

这个脚本能帮你把下面 **五大开发空间吃大户** 一次查清，**默认纯只读出报告**：
1. **Git 多开工作树**（自动兼容 `gitlab / origin / upstream` 多远端及 Merge / Squash 合并；未合并、有未提交改动、有 stash 或正被进程占用的一律 `🔒 锁定保护`）
2. **语言全局包缓存**（自动探测 `pnpm / npm / yarn / pip / uv / Cargo / Homebrew` 标准缓存目录）
3. **老项目积灰依赖目录**（`node_modules / target / .venv / .next / Pods`，只提示不强删）
4. **Downloads 内部及已归档的同内容重复包**（`sha256` 逐字节比对）
5. **Docker 未挂载闲置卷 & 构建缓存**

### 1. 一键下载并运行只读体检（不传目录也会自动探测常见代码文件夹）

**macOS / Linux**：
```bash
curl -fsSL https://raw.githubusercontent.com/liubao-cn/douyin-tools/main/EP01-dev-disk-cleanup/dev-disk-audit.py -o dev-disk-audit.py
python3 dev-disk-audit.py
```

**Windows PowerShell**：
```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/liubao-cn/douyin-tools/main/EP01-dev-disk-cleanup/dev-disk-audit.py" -OutFile "dev-disk-audit.py"
python dev-disk-audit.py
```

> **常用可选参数**：
> - 指定自己的代码父目录（支持多个）：`python3 dev-disk-audit.py --projects ~/Code ~/Workspace`
> - 扫描前先刷新远端主干状态：`--fetch`（默认仅读本地缓存，避免断网/无 VPN 时卡顿）
> - 比对 Downloads 里与归档盘一致的副本：`--archive ~/Archive`

### 2. 看清报告后，安全动手清理（可选 `--clean` 模式）

```bash
python3 dev-disk-audit.py --clean
```

加上 `--clean` 后脚本仍会**先打印完整清单并让你手动输入序号（如 `1,3` 或 `1-5` 或 `all`）确认**，然后对每一项再做实时二次复核：
- 重复文件与纯下载包缓存：**移入系统回收站 / macOS 废纸篓**（支持放回原处，绝不硬抹掉）
- `pnpm` 全局存储：只执行 **`pnpm store prune`** 清孤儿包，不破坏项目硬链接
- 已合入主干的多余工作树：执行 **`git worktree remove`**（不带 `--force`）
- 闲置 Docker 卷与缓存：执行 **`docker volume rm` / `docker builder prune -f`**
- 每次操作日志留档在 `~/.dev-disk-audit-logs/` 下供事后核对。

---

## 三、清理前的三条保命规矩

1. 标 **`🔒 自动锁定保护`** 的工作树绝对不要强删，先提交或合并进主干再说。
2. Windows 下暂不支持 `lsof` 进程占坑检测，清理工作树前请先关掉打开了对应目录的终端和编辑器。
3. 第 3 类老项目依赖目录提示（`node_modules` / `target`）请自己确认短期不用后再手动拖进回收站。

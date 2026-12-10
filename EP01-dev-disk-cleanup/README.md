# EP01：电脑硬盘总爆红？开发机全平台安全体检工具

> 对应抖音 `@_liubao` 视频：《电脑硬盘总爆红？清理管家只扫几百兆的真正原因》
> 适用平台：**Windows / macOS / Linux 通用**（纯 Python 3 标准库，无需 `pip install` 任何第三方依赖）。

---

## 方式一：不想下脚本，直接复制一行命令先摸底

打开终端（Windows 打开 PowerShell，Mac 打开“终端”），把你的代码父目录路径替换掉示例路径直接跑（全程只读，不删任何文件）：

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

## 方式二：运行全平台安全体检脚本 `dev-disk-audit.py`

这个脚本能帮你把 **Git 工作树合并状态、进程占用（Mac/Linux）、长期积灰依赖目录、同内容重复下载包（`sha256`）以及 Docker 未挂载死卷** 一次算清楚，只出体检报告，绝不删除任何文件。

### 1. 一键下载并运行（macOS / Linux）

```bash
curl -fsSL https://raw.githubusercontent.com/liubao-cn/douyin-tools/main/EP01-dev-disk-cleanup/dev-disk-audit.py -o dev-disk-audit.py
python3 dev-disk-audit.py --projects ~/你的代码父目录
```

### 2. 一键下载并运行（Windows PowerShell）

```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/liubao-cn/douyin-tools/main/EP01-dev-disk-cleanup/dev-disk-audit.py" -OutFile "dev-disk-audit.py"
python dev-disk-audit.py --projects D:\你的代码目录
```

> 可选参数：如果你的下载目录文件归档到了另一个目录，想查 `Downloads` 里哪些包已经归档过，可以加 `--archive <归档目录>`：
> `python3 dev-disk-audit.py --projects ~/Projects --archive ~/Archive`

---

## 三、拿到体检报告后，对照“三条保命规矩”安全动手

1. **规矩一：看清合并与占用再移出 Git 工作树**
   - 脚本标为 **`✓ [Git 工作树]`**（已合入 `main`/`master` 且零未提交改动）的，用标准命令安全移出（**不要加 `--force`**）：
     ```bash
     git worktree remove <工作树路径>
     ```
   - 标为 **`🔒 已保护`**（未合入主干、有未提交改动或正被后台进程占用）的，**千万别硬删**。
   - *注：Windows 下本脚本暂不执行 `lsof` 进程扫描，清理前请先关闭打开了该目录的 IDE 和终端。*
2. **规矩二：按 `sha256` 清理重复包 & Docker 闲置卷**
   - 报告里标出的重复安装包已经核对过 `sha256` 完全一致，可放心把多出来的 `(1)` `(2)` 副本移入系统回收站 / 废纸篓。
   - Docker 标为 `未挂载到任何容器` 的闲置卷与构建缓存：
     ```bash
     docker volume rm <卷名>
     docker builder prune
     ```
3. **规矩三：能进回收站 / 废纸篓，绝不直接 `rm -rf`**
   - 长期不碰的老项目 `node_modules`、`target`、`.venv` 等可重装目录，优先拖进系统回收站 / 废纸篓，确认常用项目跑得稳再彻底清空，给自己留足后悔药。

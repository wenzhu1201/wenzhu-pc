# 自己打包（文竹 PC）

仓库里只放源码和打包脚本，不含 exe、runtime、语音模型和 Ollama 大模型——这些按需自备。

## 一、打两个 exe

先准备好 Python 环境和依赖：

```powershell
python -m venv runtime
.\runtime\Scripts\python.exe -m pip install -r requirements-brain.txt -r requirements-node.txt
.\runtime\Scripts\python.exe -m pip install pyinstaller
```

再打：

```powershell
# 控制台（文竹PC.exe，约 11MB）
.\runtime\Scripts\python.exe -m PyInstaller build\文竹PC.spec --noconfirm --distpath build\dist_console --workpath build\pyi_work

# 受控端（wenzhu-node.exe，约 77MB）
.\runtime\Scripts\python.exe -m PyInstaller build\wenzhu-node.spec --noconfirm --distpath build\dist_node --workpath build\pyi_node_work
```

> 注意：一定要显式写 `--distpath`，否则产物会落到当前目录的 `dist\`。

## 二、打安装包

1. 建一个 staging 目录 `build\setup_stage\`，放进去：
   - `文竹PC.exe`（上一步产物）
   - `brain\`（源码 + 一份 `config.json`，可从 `brain\config.example.json` 复制后改）
   - `node\`（源码 + `config.json`）
   - `runtime\`（整个虚拟环境）
   - `voice\`（GPT-SoVITS 音色与模型，按需）
   - `使用说明.txt`、`启动文竹.bat`
2. 装 [Inno Setup 6](https://jrsoftware.org/isdl.php)，然后：

```powershell
ISCC.exe build\文竹PC安装包.iss
```

产物在 `dist\文竹PC安装包.exe`（约 135MB）。

## 三、不打包的东西

ASR（Qwen3-ASR）、GPT-SoVITS、Ollama 大模型（qwen 系列）都不进安装包，装完由用户自己准备：Ollama 装好后 `ollama pull qwen3.8:27b`，在控制台「大模型」页选中并应用即可。

注意控制台会自动隐藏不支持工具调用的模型（如 ui-tars），这类模型当不了文竹的大脑。

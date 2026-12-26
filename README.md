# 文竹 PC（电脑端）

**配套的头显端在这里：[文竹 XR](https://github.com/wenzhu1201/wenzhu-xr)　→　https://github.com/wenzhu1201/wenzhu-xr**

（这里是大脑、控制台和受控端；头显那颗球只是"耳朵和嘴"，两个一起装才算完整。唤醒词固定就是「文竹文竹」，两遍之间停一下也算，不用配也没法改。）

**当前版本：1.5**（2026-12-26，与头显端同步）：控制台换新外观（深海蓝 + 圆角卡片 + 胶囊按钮），语音识别可选云端接口、可自动扫本机已有模型；「语音合成 · 声音」页能自动检测并一键拉起你自己的 GPT-SoVITS，**念白只用你自己的声音**（系统女声已移除，没起来就不出声，启动时自动拉起并预热）；大脑日志统一 UTF-8，旧日志也能正确显示。头显端 1.5 的设置面板整块可拖、球自动让位，具体见 [文竹 XR](https://github.com/wenzhu1201/wenzhu-xr)。

## 一键安装（推荐）

**[⬇ 下载 文竹 PC 1.5 安装包（135 MB）](https://github.com/wenzhu1201/wenzhu-pc/releases/tag/v1.5)** — 双击一路下一步，桌面上出现「文竹」，打开就自己把大脑带起来。

- 安装包自带 Python 运行时，**不用装 Python、不用 pip、不用配环境**
- 内含控制台、大脑、受控端、音色干音；**不含**大语言模型 / ASR 模型权重 / GPT-SoVITS（这三样留在你自己电脑上，装完在控制台里选）
- 想手动部署、只跑源码，见下面「装」


![本机 / 局域网：扫到哪台电脑上的 Ollama 有哪些模型就列哪些，选一个点「应用」立刻切过去，不用重启](docs/screenshots/pc1.png)

![云端 / 自定义 OpenAI：DeepSeek 这类接口填服务商、地址、模型名、Key，先探通再保存](docs/screenshots/pc2.png)

![语音识别：三档预置（faster-whisper small、千问 0.6B / 1.7B），有显卡走显卡、没有退 CPU；也可以切云端接口](docs/screenshots/pc3.png)

![语音合成 · 声音：念白固定就是你自己的声音（9880 已连上），这里只填 GPT-SoVITS 的地址和它的目录，没有别的音色可选](docs/screenshots/pc4.png)

## 它是一套：这里是电脑端，头显那边只有一颗球

大模型、语音识别、语音合成、开程序截屏按键，全在这台电脑上；头显只是"耳朵和嘴"。所以头显里的画面也放这一份——戴上去看到的就是这些：

![头显 · 待机就一颗球浮在场景里，捏住球上下拖能调远近，下面给出「近了 8 cm」这样的提示](docs/screenshots/xr1.jpeg)

![头显 · 捏一下球弹出「文竹 · 设置」：按住最上面那条可以把整块面板左右上下拖走，球自动缩到边上让开；「大模型」页列的就是这台电脑上真有的模型](docs/screenshots/xr2.jpeg)

![头显 · 「语音识别」页：这里选过的 faster-whisper / 千问 ASR，头显那头也是一档一档列出来点着换](docs/screenshots/xr3.jpeg)

头显端在另一个仓库：[**文竹 XR**](https://github.com/wenzhu1201/wenzhu-xr)。

大脑 + 桌面控制台 + 受控端，三件套都在这个目录。

- **大脑**（`brain/`）：一个本地 HTTP/WebSocket 服务（默认 `127.0.0.1:8770`），接大模型、认语音、合成语音、执行工具
- **控制台**（`console/`）：真正的 Windows 窗口程序，显示状态、选模型、选语音识别、试一句话、看日志、一键启停
- **受控端**（`node/`）：装在任何一台要被操作的电脑上，连回大脑执行"开程序、截屏、按键"这类动作

## 直接跑打包好的控制台

`release\文竹PC.exe` 就是控制台本体（12 MB，免安装，双击即开）。它自带 Python 运行时，**不用先装 Python、不用 pip**；大脑和受控端还是按下面「装」那两步走一遍即可，装完 exe 会自动找到本机的大脑。

> 源码在 `console/wenzhu_console.py`；改完想重新打包，用 PyInstaller 打这一个文件就行。

## 装

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

它会建 `runtime\` 虚拟环境、装依赖、开防火墙端口 8770/8771。

然后准备配置：

```powershell
copy brain\config.example.json brain\config.json
copy node\config.example.json  node\config.json
```

`brain\config.json` 里主要改这几项：

| 字段 | 说明 |
|---|---|
| `server.token` | 局域网口令，头和受控端都要一致 |
| `llm.base_url` / `model` | Ollama 地址和模型名，或云端 OpenAI 兼容接口 |
| `asr.backend` | `whisper` 或 `qwen`，也可以启动后在控制台里点 |
| `tts.provider` | 固定 `gptsovits`（只用你自己的声音）。写 `edge` 也会被强制改回来，系统女声已经去掉了 |
| `tts.gptsovits.dir` | 你自己 GPT-SoVITS 的目录（有 `api_v2.py` 的那层），控制台「自动检测」会自动填 |
| `tts.gptsovits.ref_audio_path` | 参考干音，留空就用随包的 `voice\prompt.wav` |
| `llm.ollama_hosts` | 除本机外还想让头显里能选的机器，例如 `[{"label":"3080Ti","base_url":"http://192.168.31.11:11434"}]`。**不给就只列本机** |

> 模型列表和语音识别选项都是「这台电脑上真有什么就列什么」：本机 ollama 有几个模型就列几个；
> 千问权重的目录和解释器不在、就不列千问；云端 Key 没填、就不列云端。
> 换一个人装，他看到的是他自己电脑上的东西，不会出现别人的机器名或别人的模型名。

## 起

```powershell
启动文竹.bat
```

或者双击控制台 `文竹PC.exe`（没有的话用 PyInstaller 打包，见下），控制台会自己把大脑拉起来。

## 控制台能干什么

- **本机 / 局域网**：扫到哪台电脑上的 Ollama 有哪些模型，点一下换过去
- **云端 / 自定义 OpenAI**：填 `base_url + 模型名 + API Key`，先探通再保存
- **语音识别**：三种选法。① 三档预置（faster-whisper small、千问 Qwen3-ASR 0.6B / 1.7B）；② 「扫一遍本机」自动翻你硬盘上的 whisper / 千问模型直接列进下拉框，或「选文件夹…」自己指（whisper 认 `model.bin`，千问认 `config.json` + `*.safetensors`，还能指定跑千问的 `python.exe`）；③ 「云端接口」走任何 OpenAI 兼容的 `/audio/transcriptions`（OpenAI / Groq / 硅基流动 / 自定义地址+模型名+Key），电脑弱也不怕
- **语音合成 · 声音**：念白不封在 exe 里，而是接你自己那份 GPT-SoVITS，**只用你自己的声音**。①「自动检测」先看 9880 通不通、再扫本机常见目录找 `api_v2.py`；②「启动服务」用它自带的 `runtime\python.exe` 把 `api_v2.py` 拉起来（等端口就绪才返回）；③「应用」保存地址/目录，顺手探一句；④「试听」当场合成一句话给你听。参考干音固定用 `voice\prompt.wav`（换谁的电脑都是同一个音源），没有它就用 `config.json` 里的 `ref_audio_path`。**没有系统女声兜底**：GPT-SoVITS 没起来就宁可不出声，不会再突然变成别的女声；大脑启动时会先自己尝试拉起服务并预热一句
- **试一句话**：等于对着头显说话，用来验证整条链路
- **启停**：启动 / 重启 / 停止大脑，重启本机受控端

## 受控端（其他电脑）

```powershell
node\install_node.bat      # 装依赖
node\register_task.ps1     # 开机自启
node\start_node.bat        # 立刻起一个
```

`node\config.json` 里 `token` 要和大脑一致；`brain` 留空就靠局域网 UDP 广播自动找。

## 打包控制台

```powershell
runtime\Scripts\python.exe -m PyInstaller --noconfirm --onefile --noconsole ^
  --name 文竹PC --icon dist\文竹.ico --distpath dist --workpath build\console ^
  --specpath build console\wenzhu_console.py
```

## 依赖的模型（不在仓库里）

| 用途 | 用什么 | 说明 |
|---|---|---|
| 对话/决策 | Ollama 任意模型 | 例 `qwen3-vl:4b`，也能接云端 |
| 语音识别 | 本机 faster-whisper / 千问 Qwen3-ASR，或云端 OpenAI 兼容接口 | 有显卡自动走显卡，没有退 CPU；电脑弱可切云端 |
| 语音合成 | GPT-SoVITS（唯一音色来源） | 念白只用这一条路（几 GB，装在自己电脑上，不进仓库也不封进 exe）；没起来就没声，不退回系统女声 |

`voice\prompt.wav` 是参考干音（10~20 秒，200 多 KB）：放进安装目录后，不管对方的 GPT-SoVITS 装在哪，念出来都是这个音源。仓库里不放任何人的干音，自己录一段放进去即可。

千问 ASR 要用一个装好 `transformers>=4.58 + qwen-asr` 的 Python，在控制台「语音识别」页里指定那个 `python.exe` 就行。


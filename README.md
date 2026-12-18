# Glyph Quest · 字形修复局

把一个不完整的字库，玩成一场阅读冒险。

Glyph Quest 是一个**网页阅读器 + 修复游戏 + 字形修补工具**三合一程序：你在浏览器里读书，遇到缺字、错字、乱码的字就把它标记出来；后台用 [zi2zi](https://github.com/kaonashi-tyc/zi2zi) 生成候选字形，你来挑出正确的那一个；读完一章、退出游戏时，所有被采用的候选会合并进原始字体，导出一份全新的 OTF 字体文件。

> 简而言之：**边读边修字，读完得到一套可用的字体。**

---

## 它是什么

| 玩法 | 说明 |
| --- | --- |
| 📖 阅读器 | 支持 TXT / EPUB 电子书连续阅读，首页可直接打开本地 EPUB；也内置了几十篇短文，还可接入任意 OpenAI 兼容接口让 AI 无限写新文章 |
| 🎮 游戏 | 每个字渲染成“上排当前字形 / 下排参考字形（Ref）”逐字对照；点击标记坏字，后台排队出 3 个候选字形，玩家点击挑选、可撤销、可重试 |
| 🛠️ 字形修复 | 退出游戏时把采用的字形以原生轮廓合入 Base 字体（CFF 结构逐表保留、指标不变），导出可直接安装使用的 .otf；进度存服务器，跨设备继续 |

## 快速开始

### 0. 准备你的字体（仓库不带任何字体）

本程序**不内置任何字体**。请准备两个字体文件：

- **Base 工作字体**：被修复/替换的字体（缺字、错字的那一个）。
- **Ref 内容参考字体**：决定字形风格的上排对照字体（推荐使用思源宋体 / Source Han Serif 这类简体中文全的字体）；不填则退化为 Base 自身。

### 1. 安装依赖

```bash
pip install -r requirements.txt
# 可选：首页局域网二维码
pip install qrcode
```

### 2. 配置字体与模型

两种方式二选一（或组合使用，UI 设置优先）：

**方式 A：设置页**（推荐）
启动后打开 `http://127.0.0.1:8788`，进入设置面板填写 Base / Ref 字体路径、zi2zi 仓库目录、checkpoint 等，保存即写进配置文件。

**方式 B：环境变量**

| 变量 | 含义 |
| --- | --- |
| `GLQ_FONT` | Base 工作字体路径 |
| `GLQ_REF_FONT` | Ref 参考字体路径（可选） |
| `GLQ_REF_INDEX` | Ref 字体的字形索引，默认 `0` |
| `ZI2ZI_ROOT` | zi2zi-JiT 仓库目录 |
| `GLQ_MODEL_DIR` | 存放 `*.pth` 模型的目录（设置页会自动列出） |
| `GLQ_CHECKPOINT` | 默认 checkpoint 路径 |
| `GLQ_DATA_DIR` | 数据目录（会话/存档），默认 `~/.glyph-quest` |
| `GLQ_CONFIG` | 配置文件路径，默认 `<GLQ_DATA_DIR>/settings.json` |
| `GLQ_PORT` | 端口，默认 `8788` |

### 3. 运行

```bash
python server.py            # 0.0.0.0:8788
# 或指定端口
python server.py --port 9000
```

Windows 双击 `run.bat`、Linux/macOS 执行 `run.sh` 亦可（可用 `GLQ_PYTHON` 指定解释器）。

打开 `http://127.0.0.1:8788`（手机同局域网访问时，电脑会打印手机可用的地址）。**字体未配置时服务照常启动**，首页与设置页可用，但开始游戏会明确提示你先配置字体。

## 玩法流程

1. **阅读**：首页选择内置文章、打开 EPUB/TXT，或启用设置页里的“无限文章 AI”。
2. **对照**：正文逐字渲染，上排为当前工作字体，下排为 Ref 参考字形。
3. **标记**：点击看起来不对的字，进入该字的候选择界面；后台排队调用 zi2zi 生成 3 个候选（每批共享一次模型加载，进度实时显示）。
4. **挑选**：在候选中点中正确字形 → “采用”；选错了可以撤销、重新挑选或重试生成。
5. **翻篇**：读完好字再翻下一篇/下一章；BOOK 模式带章节目录，可随时跳转。
6. **退出打包**：点击退出，程序把所有已采用的字形合并进 Base 字体，生成 `<字体名>-<时间戳>.otf`，直接下载安装。

## 存档

会话（游戏进度、已采用字形）保存在服务器的数据目录 `~/.glyph-quest/sessions/`（可用 `GLQ_DATA_DIR` 覆盖），支持退出后重新打开继续，也支持手机与电脑共享同一存档。存档**不进入 Git 仓库**。

## 网络与代理

- 文章 AI 通过 OpenAI 兼容接口（DeepSeek / OpenAI / LM Studio / 自定义）调用。
- 默认**使用系统代理**：自动读取 `HTTP(S)_PROXY` / `http(s)_proxy` / `ALL_PROXY` 环境变量；Windows 下还会读取“Internet 选项 → 局域网设置”里的系统代理；HTTPS 请求经代理 `CONNECT` 隧道转发，HTTP 请求走代理明文转发；`127.0.0.1`/`localhost` 始终直连（LM Studio 本地服务不受影响）。若环境没有配置任何代理，则为直连。

## zi2zi 模型说明

字形生成依赖外部项目 [zi2zi-JiT](https://github.com/kaonashi-tyc/zi2zi)（一个 zi2zi 的 PyTorch 实现），它**不在本仓库内**：

1. 准备好训练好的 checkpoint（`*.pth`），放入任意目录并在设置页指定。
2. 用你自己的字体数据训练，或使用社区公开的模型权重。
3. 在设置页填入 `zi2zi_repo`（仓库目录）与 `checkpoint`，保存后即可开始生成。

> 提示：候选质量取决于模型与 Ref 字体。Ref 字体字形风格越接近你想要的最终效果，候选越准。

## 目录结构

```
glyph-quest/
├── server.py            # 后端（ThreadingHTTPServer，纯标准库 + 少量依赖）
├── core/                # 游戏逻辑（game / buildfont / candidates / ebooks / articles / config）
├── tools/               # zi2zi 生成子进程入口
├── vendor/              # assemble_font.py：字形合入原始字体的独立工具
├── web/                 # 纯静态前端（index.html / app.js / style.css）
├── requirements.txt
├── run.bat / run.sh     # 启动脚本（GLQ_PYTHON 指定解释器）
└── settings.example.json
```

运行时产生的字体、模型、会话、配置默认在 `~/.glyph-quest/`，**不会弄脏 Git 工作区**。真正做字形修复时常用的独立工具：

```bash
python vendor/assemble_font.py \
    --font "Base.otf" \
    --generated-dir <候选 PNG 目录> \
    --output "Base_fixed.otf"
```

## 常见问题

- **首页提示没有字体**：未配置 Base/Ref，见“快速开始”第 2 步。
- **生成候选报“checkpoint 不存在”**：在设置页选一个 `GLQ_MODEL_DIR` 下的 `.pth`，或填环境变量。
- **AI 文章连不上**：确认接口地址与密钥；程序会自动走系统代理；`127.0.0.1` 本地接口直连。
- **手机打不开**：确认与电脑同一局域网，用启动时打印的手机地址（含端口）。
- **git push 需要代理**：GitHub 推送如需走代理，`git config --global http.proxy http://127.0.0.1:<端口>`（与系统代理一致）。

## License

MIT
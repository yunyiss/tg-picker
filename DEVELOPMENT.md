# tg-picker 开发文档

> 🌐 语言 / Language：**中文** ｜ [English](DEVELOPMENT.en.md)
>
> 面向使用者的说明请看 [README.md](README.md)。本文档面向开发者与维护者：
> 目录与文件、解密内核的边界、多语言实现、测试与打包发布。

---

## 一、目录结构

```
tg-picker/
├─ run.cmd                        启动脚本（相对路径调用根入口）
├─ launcher.py                    根入口薄壳（→ tgp.ui.launcher）
├─ tgp/
│  ├─ paths.py                    资源根（locales / _vendor / 程序目录）
│  ├─ app_paths.py                数据目录解析（便携 / 用户目录）
│  ├─ i18n.py                     翻译内核
│  ├─ ui_kit.py                   无 Tk 的共享工具与几何常量
│  ├─ core/
│  │  ├─ cache_source.py          缓存解密/索引/缩略图/保存
│  │  ├─ cache_service.py         缓存服务层（扫描/清理/配置）
│  │  ├─ online_core.py           API 核心（Worker/Prompter/命名/代理）
│  │  ├─ naming.py                输出文件命名模板渲染
│  │  ├─ filters.py               筛选表达式解析与匹配
│  │  ├─ dedupe.py                保存历史索引（身份 + SHA-256 去重）
│  │  ├─ save_report.py           保存报告：逐条状态、跳过/失败、仅异常时落盘
│  │  ├─ secret_store.py          Windows DPAPI 凭据加解密
│  │  └─ tdata_passcode.py        Telegram 7.3.1 KD2 本地密码适配
│  └─ ui/
│     ├─ lang.py                  语言机制（LangMixin）
│     ├─ style.py                 共用色板与 ttk 样式
│     ├─ icons.py                 自绘线性图标
│     ├─ dpi.py                   DPI 换算与默认窗口尺寸
│     ├─ shell.py                 工作台外壳（顶栏/侧栏/命令栏/网格/操作条）
│     ├─ widgets.py               胶囊按钮、空状态
│     ├─ card_renderer.py         缩略图卡片绘制
│     ├─ virtual_grid.py          Canvas 虚拟化缩略图网格
│     ├─ viewer.py                两模式共用媒体查看器
│     ├─ grid_focus.py            网格键盘焦点与按键分发
│     ├─ image_cache.py           查看器原图/预览 LRU 缓存
│     ├─ log_drawer.py            两模式共用日志抽屉（拖拽高度、报告展示）
│     ├─ report_window.py         保存报告窗口（失败项查看与重试）
│     ├─ firstrun.py              首次数据位置选择
│     ├─ launcher.py              模式选择
│     ├─ cache_app.py             本地缓存模式 GUI
│     └─ online_app.py            API 模式 GUI
├─ locales/                       语言资源（zh.json / en.json）
├─ _vendor/tg_scoop/              解密内核（上游原样副本）
├─ tests/                         pytest 测试
└─ packaging/ / pyproject.toml / requirements*.txt
```

> 说明：代码采用 `tgp/` 包分层，根目录只留入口、资源、测试、打包与文档。
> 只读资源（`locales` / `_vendor`）与程序目录统一由 `tgp/paths.py` 解析，
> 不再依赖各模块的 `Path(__file__)` 相对层级，因此模块可以自由分层。

---

## 二、文件说明

| 文件 | 作用 |
|---|---|
| `tgp/core/cache_source.py` | 缓存解密与读取（TDEF、索引、缩略图缓存、抽帧、输出格式过滤） |
| `tgp/core/cache_service.py` | 缓存服务层：路径常量、`load_cache()`、清理缓存、配置读写 |
| `tgp/core/online_core.py` | API 核心：媒体识别/命名/代理、`Worker`/`Prompter`、会话权限收紧、配置读写（敏感字段 DPAPI 加密） |
| `tgp/core/naming.py` | 输出文件命名模板：占位符替换、大小格式化与 Windows 文件名净化 |
| `tgp/core/filters.py` | 筛选表达式：`size/date/kind/ext/name` 解析、校验与匹配 |
| `tgp/core/dedupe.py` | 保存历史索引：身份键 + SHA-256，原子落盘；保存前查重、保存后登记 |
| `tgp/core/save_report.py` | 保存报告：逐条状态（成功/跳过/失败/取消）、摘要与 JSON 落盘；全部成功时不生成 |
| `tgp/core/secret_store.py` | Windows DPAPI 凭据加解密；非 Windows 原样返回，交给文件权限 |
| `tgp/core/tdata_passcode.py` | Telegram 7.3.1 KD2 本地密码（Argon2id/scrypt）适配；旧格式交给 tg-scoop |
| `launcher.py` | 根入口薄壳：调用 `tgp.ui.launcher.main()` |
| `tgp/ui/launcher.py` | **统一启动入口**：先展示模式选择界面，再进入对应模式 |
| `tgp/ui/shell.py` | 两模式共用工作台外壳：顶栏 / 侧栏 / 命令栏 / 网格区 / 操作条 / 状态栏 |
| `tgp/ui/widgets.py` | 自绘控件：`PillButton`、`EmptyState` |
| `tgp/ui/card_renderer.py` | 缩略图卡片绘制与信息行 |
| `tgp/ui/virtual_grid.py` | Canvas 虚拟化缩略图网格（可见项复用） |
| `tgp/ui/viewer.py` | 两模式共用媒体查看器：缩放/平移、按需原图、进度/超时/取消、保存反馈 |
| `tgp/ui/grid_focus.py` | 网格键盘焦点模型与按键分发 |
| `tgp/ui/image_cache.py` | 查看器原图/预览 LRU 缓存 |
| `tgp/ui/log_drawer.py` | 两模式共用日志抽屉：开关、拖拽高度、报告与失败项展示 |
| `tgp/ui/report_window.py` | 保存报告窗口：逐条状态、打开所在目录、失败项重试 |
| `tgp/ui/dpi.py` | DPI 换算与默认窗口尺寸 |
| `tgp/ui/icons.py` | 统一线性图标绘制 |
| `tgp/ui/cache_app.py` | **本地缓存模式** GUI（方法①） |
| `tgp/ui/online_app.py` | **API 模式** GUI（方法②，Telethon） |
| `tgp/i18n.py` | 国际化内核：载入语言资源、`t(key)` 取词、切换语言并通知界面刷新 |
| `tgp/ui_kit.py` | 与界面无关的通用工具（`human_size` / `unique_path` / 配置读写 / 硬件检测、并发档位推荐与低配钳制）与共享常量 |
| `tgp/ui/lang.py` | 语言切换的界面机制（`LangMixin`）＋两模式逐字相同的界面骨架方法，三个界面共用 |
| `tgp/ui/style.py` | 共用色板 + ttk 样式构造：`register_common()`（容器/文字色阶/按钮/输入/复选）、`register_progressbar()`、分段按钮；差异项（滚动条配色）由各界面自定 |
| `tgp/app_paths.py` | 「数据目录」解析：便携（程序旁 `data/`）/ 用户目录，跨平台；供所有运行时产物定位 |
| `tgp/paths.py` | 只读资源根与程序目录解析（源码 / PyInstaller 冻结统一） |
| `tgp/ui/firstrun.py` | 首次启动的数据存放位置选择对话框（便携 / 用户目录） |
| `locales/zh.json`、`locales/en.json` | 语言资源文件（中文 / 英文，键集合一致） |
| `_vendor/tg_scoop/` | 解密内核（上游 tg-scoop 原样副本，MIT，含 LICENSE） |
| `run.cmd` | 启动脚本（调用 `launcher.py`） |
| `requirements.txt` / `requirements-dev.txt` | 运行依赖 / 开发测试依赖（pytest、ruff、mypy、PyInstaller） |
| `pyproject.toml` | 项目元数据与 ruff、mypy、pytest 配置（依赖只在上面的 txt 里声明） |
| `tests/` | pytest 测试套件（详见「六、运行测试」） |
| `LICENSE` | MIT 许可 + 第三方代码标注 + 免责声明 |
| `THIRD-PARTY-NOTICES.txt` | 发布包内第三方声明：内置裁剪版 ffmpeg 的 LGPL 许可、源码地址与重建配方（随包分发） |
| `licenses/` | 随包分发的完整第三方许可文本（Python、Tcl/Tk、OpenSSL、Pillow、Telethon 等） |
| `CHANGELOG.md` | 变更记录（中文） |
| `README.md` / `README.en.md` | 面向使用者的说明（中 / 英） |
| `DEVELOPMENT.md` / `DEVELOPMENT.en.md` | 本文档（开发说明，中 / 英） |

---

## 三、解密内核的来源与边界

`_vendor/tg_scoop/` 是从上游**原样复制**的 4 个文件（`__init__.py`、
`exceptions.py`、`tdata_reader.py`、`cache_decryptor.py`），负责最不能写错的
密码学部分：`TDF$` 容器解析、LocalKey 派生（PBKDF2-HMAC-SHA512）、
AES-256-IGE 解本地密钥块、`TDEF` 容器解析与 AES-256-CTR 解密。

本项目自己实现的是内核**之外**的全部部分：缓存遍历与索引、类型嗅探、
缩略图生成（含 ffmpeg 抽帧）、以及全部 GUI 与交互逻辑。

加载优先级（见 `cache_source.find_decryptor_src()`）：
`TG_SCOOP_SRC` 环境变量 → **`_vendor/`（默认）** → 同级 `tg-scoop/src`（开发兜底）。

---

## 四、多语言（i18n）实现

### 语言资源文件

用户可见文案全部集中在这两个文件里，键名用**点号命名空间**（如 `cache.setup.browse`）：

```
locales/zh.json     中文（默认语言，键最全）
locales/en.json     英文（键集合与 zh.json 严格一致）
```

取值可含命名占位符，由 `t()` 做格式化。两个文件用的是**同一个键**、不同语言的值：

`locales/zh.json`

```json
{ "common.count_selected": "已选 {n} 个　{size}" }
```

`locales/en.json`

```json
{ "common.count_selected": "Selected {n} · {size}" }
```

代码里取词统一走 `i18n.t("键名", 参数=值)`：

```python
from tgp.i18n import t
self.b_save.configure(text=t("cache.bottom.save_n", n=3))   # → 保存选中（3）
```

`t()` 永远不会抛错：当前语言缺该键时回退默认语言（中文），再缺则原样返回键名。

### 新增一种语言（例如日语）

无需改动任何业务代码，三步即可：

1. **复制** `locales/zh.json` 为 `locales/ja.json`，逐条翻译**值**（**键名不要改**）；
2. 在 `i18n.py` 顶部的 `LANGUAGES` 里登记语言码与显示名：

   ```python
   LANGUAGES = {"zh": "中文", "en": "English", "ja": "日本語"}
   ```

3. 运行自检确认没有漏翻或占位符写错：

   ```cmd
   .venv\Scripts\python.exe -m pytest tests/test_i18n.py
   ```

自检会校验：两份资源键集合一致、每条取值的 `{}` 占位符一致且非空、源码里所有
`t("...")` 的键都有资源、切换语言时界面通知正常，并在**英文模式下遍历两个界面的
控件树（含下拉框与画布文字）**，确认没有任何中文残留。

### 说明

- 未引入任何第三方本地化依赖（不用 gettext / `.po` / `.mo`），纯 JSON + 标准库。
- 内部标识**不参与翻译**：媒体类型取值 `image/video/photo/file`、缓存文件名前缀
  `tg_`、扩展名、按日期分目录的 `YYYY-MM-DD` 格式等，保证既有配置与测试都兼容。
- 旧版 `cache_config.json` 里以中文文本保存的排序项（如 `"日期 新→旧"`）会在读取时
  自动迁移成内部键（`date_desc`），无需手工改配置。
- `run.cmd` 在虚拟环境缺失时的提示为纯 ASCII（英文）——`.cmd` 按系统代码页解析，
  用非 ASCII 会踩坑。

---

## 五、安装依赖

```cmd
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt        :: 只跑工具
.venv\Scripts\pip install -r requirements-dev.txt    :: 加上测试与 lint（含上面这份）
```

---

## 六、运行测试

```cmd
.venv\Scripts\python.exe -m pytest                   :: 全部用例
.venv\Scripts\python.exe -m pytest -m "not gui"      :: 跳过需要显示器的 GUI 用例
.venv\Scripts\python.exe -m pytest -m gui            :: 只跑 GUI 用例
.venv\Scripts\python.exe -m ruff check .             :: 静态检查
.venv\Scripts\python.exe -m mypy                     :: 类型检查（13 个纯逻辑模块）
```

> 调试时也可直接 **`python launcher.py`**：从终端启动会保留控制台输出；只有用 `run.cmd`（`pythonw`）
> 启动时才会把 stdout/stderr 接管到 `logs/tg_picker.log`。

| 测试文件 | 覆盖面 | 依赖 |
|---|---|---|
| `tests/test_i18n.py` | 两份资源键一致、占位符一致、源码键全覆盖、切换行为；英文模式遍历界面确认无中文残留 | 无 tdata；最后两项需显示器 |
| `tests/test_cache_source.py` | 定位解密内核、派生 LocalKey、枚举/解密/嗅探/缩略图、索引读写与失效、tdata 只读 | 需真实 tdata |
| `tests/test_cache_picker_logic.py` | 读取缓存、输出类型过滤、保存（含重名不覆盖）、按日期分目录、单条导出、清理缓存（只删缓存产物）、索引复用率 | 需真实 tdata |
| `tests/test_online_core.py` | API 核心无 Tk 导入、代理/命名等纯工具函数 | 无 |
| `tests/test_naming.py` | 命名模板：空模板保持默认、全部占位符、扩展名不重复、非法字符净化 | 无 |
| `tests/test_filters.py` | 筛选表达式：各字段解析、类型/扩展名归一、日期与大小边界、错误码 | 无 |
| `tests/test_dedupe.py` | 去重索引读写；缓存与 API 保存跳过身份/摘要重复项 | 无 |
| `tests/test_save_report.py` | 保存报告：逐条状态、跳过/失败/取消统计、仅异常时生成 JSON | 无 |
| `tests/test_report_window.py` | 报告窗口：构建、逐条展示、失败项重试回调 | 需显示器 |
| `tests/test_cache_service.py` | 缓存服务无 Tk 导入、可清理产物路径 | 无 |
| `tests/test_security.py` | DPAPI 配置加解密、日志脱敏、配置原子写入、Windows 保留设备名 | 无 |
| `tests/test_tdata_passcode.py` | 7.3.1 KD2 本地密码：Argon2id / scrypt / 旧 PBKDF2 回退 / 错误映射 | 无（合成夹具）；真实 tdata 用例可选 |
| `tests/test_ui_kit.py` | 路径工具（重名加序号、绝不覆盖）；无控制台日志接管；EXIF 方向转正；硬件检测与并发档位推荐 | 无 |
| `tests/test_viewer.py` | 查看器纯逻辑与 GUI：缩放/平移/索引、加载框、按需原图、真实进度、取消、预览升级、保存提示 | 无 tdata；GUI 项需显示器 |
| `tests/test_image_cache.py` | 原图/预览 LRU：条数与字节上限、原图不被预览降级、clear | 无 |
| `tests/test_grid_focus.py` | 网格键盘焦点：移动/翻页/边界、自动滚入视野；两模式按键与焦点描边 | 无；GUI 项需显示器 |
| `tests/test_gui_online.py` | API 模式 GUI：建窗、队列分支、单元格选中、语言切换、验证码回填；查看器缓存复用/取消/超大图提示 | 需显示器（不联网） |
| `tests/test_gui_cache.py` | 本地缓存模式 GUI：虚拟化渲染、滚动性能、选择操作、语言切换、打开目录（含失败回退） | 需真实 tdata + 显示器 |
| `tests/test_gui_launcher.py` | 统一入口：模式选择界面构建、语言切换、选后进入对应模式 | 需显示器（不联网） |
| `tests/test_gui_consistency.py` | 两模式 UI 结构一致性：操作条版式、进度/状态位置、分区标题、空状态；卡片几何/色板/样式同源；Shift 连选与视频角标 | 需显示器 |
| `tests/test_app_paths.py` | 数据目录解析（便携/用户目录/环境变量覆盖）、marker 落盘、便携不可写回退、两模式默认导出目录一致 | 无 |
| `tests/test_firstrun.py` | 首次启动的数据位置选择（对话框与落盘、已有选择不再询问） | 需显示器 |
| `tests/test_packaging.py` | 打包脚本结构自检：随包携带 LICENSE / 第三方声明，且声明覆盖内置 ffmpeg 的 LGPL | 无 |

- 找不到 tdata 时相关用例会**跳过**（`skip`，不算失败）；可用环境变量
  `TDATA_PATH` 指定：`set TDATA_PATH=D:\Telegram\tdata`。
- 若本机 tdata 设了**本地锁定密码**，跑真实 tdata 用例前设置 `TGP_TDATA_PASSCODE`
  （只用于测试进程，不写入仓库）；未设置时相关用例会按「需要密码」失败。
- 没有显示器（如 Linux 无 X）时 GUI 用例同样会跳过。
- CI（`.github/workflows/ci.yml`）在 Ubuntu / Windows × Python 3.11–3.13 上跑**完整套件**：
  Linux 用 `xvfb-run -a` 提供虚拟显示器，因此 GUI 用例也会执行；没有真实 tdata 的用例仍会跳过。
  Release 的 gate 也使用同一套完整测试。
- 测试**不会**改写你的语言偏好（只调 `i18n.set_language`，不调会写
  `language.json` 的 `on_lang_change`），也不会写入 tdata。

---

## 七、打包与发布

发布形态是**独立可执行包**：各平台各自构建一次（当前为 **Windows / Linux**；macOS 待实机
验证后再加入），内置随包分发的裁剪版 ffmpeg，用户下载解压即用（无需 Python / 无需安装任何依赖）。构建脚本在 `packaging/`：

```cmd
:: 1) 构建"只解码"的最小 ffmpeg（约 5MB；需要 gcc + nasm + make）
bash packaging/build_ffmpeg.sh ffmpeg-bin
:: 2) 打成 onedir（默认输出 dist/tg-picker）
python packaging/build_app.py ffmpeg-bin/ffmpeg.exe --dist dist
```

- Windows 上第 1 步建议在 **Git Bash + MinGW-w64**（`gcc`/`nasm`/`mingw32-make`）下执行。
  注意：Git Bash 里的 `find` 会被 Windows 自带的 `find.exe` 抢占、报 `FIND: Parameter format not correct`；
  先 `export PATH="/usr/bin:/bin:$PATH"` 再跑即可（CI 用 msys2 shell，不受此影响）。
- 打 tag（`v*`）会触发 `.github/workflows/release.yml`：
  - `gate` 先跑 ruff / mypy / pytest，并校验 tag 与 `pyproject.toml` 版本号一致
  - `ubuntu-22.04` / `windows-latest` 各构建一次，产物命名为
    `tg-picker-<版本>-linux-x64.zip` / `tg-picker-<版本>-win64.zip`
  - `publish` 汇总产物并生成 `SHA256SUMS.txt`，创建一个 **draft** Release；
    人工检查发布说明与附件后再在 GitHub 上发布
  - 手动 `workflow_dispatch` 只构建并上传 workflow artifact，不创建 Release
  - macOS 待实机验证后再加回 matrix
- **二进制不进仓库**：仓库只存构建脚本与那份 `configure` 配方（`packaging/build_ffmpeg.sh`）；
  `dist/`、`build/` 均已加入 `.gitignore`。

---

## 八、代码风格

- `ruff` 只启用确定性检查（`E/F/I/UP/B`，外加圈复杂度 `C90≤15` 与命名 `N`），**不做**格式化重排；`_vendor/` 不参与检查。
- `mypy` 只覆盖**纯逻辑**模块（`core/cache_source`、`core/cache_service`、`core/online_core`、
  `core/naming`、`core/filters`、`core/dedupe`、`core/secret_store`、`core/tdata_passcode`
  与共享叶子模块 `ui_kit` / `ui/lang` / `ui/style` / `i18n` / `app_paths`）；两个 GUI 大文件暂不纳入。
- 换行符由 `.gitattributes` 约束：源码与配置 LF、`.cmd`/`.bat` 为 CRLF。
  若在引入这些约定之前克隆过仓库，执行一次归一即可：

  ```cmd
  git add --renormalize .
  git commit -m "chore: 统一换行符为 LF"
  ```

---

## 九、致谢

- 解密内核来自 **[GarrettFynn/tg-scoop](https://github.com/GarrettFynn/tg-scoop)**
  （MIT）——它把 Telegram Desktop 的 `tdata` 密钥派生与 `TDEF` 缓存解密
  整理成了可复用的实现。本项目直接复用了这四个文件
  （见 `_vendor/README.md`）；本项目自己实现的是缓存遍历与索引、
  类型嗅探、缩略图与抽帧、以及全部 GUI 与交互逻辑。
- 上游把该算法写清楚，是本工具能存在的前提。

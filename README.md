<div align="center">

# tg-picker

**Telegram 图片/视频挑选器 —— 绕过「禁止保存」，缩略图墙浏览、点选即存。**

![Windows 10/11](https://img.shields.io/badge/Windows-10%2F11-0078D6?logo=windows&logoColor=white)
![Linux x64](https://img.shields.io/badge/Linux-x64-FCC624?logo=linux&logoColor=black)

![release](https://img.shields.io/github/v/release/yunyiss/tg-picker?label=release&color=success)
![license](https://img.shields.io/github/license/yunyiss/tg-picker?label=license&color=blue)
![python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)

[快速开始](#快速开始) · [下载](https://github.com/yunyiss/tg-picker/releases) · [更新日志](CHANGELOG.md) ·
[参与贡献](DEVELOPMENT.md) · [English](README.en.md)

</div>

Telegram 的群组/频道可以开启 **「禁止保存」**（Restrict Saving Content），
开启后官方客户端会隐藏保存与转发按钮，图片视频只能看、存不下来。

本工具提供**两种**把内容存下来的方法，共同点是：
**缩略图墙浏览 → 点选想要的 → 只保存选中的**，不必整群全量导出。

| 模式 | 原理 | 数据来源 | 需要凭据 |
|---|---|---|---|
| **① 本地缓存模式** | 解密本机已缓存的媒体 | Telegram `tdata` 缓存 | **不需要** |
| **② API 模式** | 用账号 API 直接下载 | Telegram 服务器 | 需要 api_id / api_hash |

> 两种模式共用一个启动入口：双击 `run.cmd`，先在**模式选择界面**选一个，再进入对应流程。

> ### 为什么这两种能work？
> Telegram 官方协议对"禁止保存"的处理是**分离**的：服务器**硬拒绝转发**
> （错误码 `CHAT_FORWARDS_RESTRICTED`），但对"保存"只是**请求客户端自律**
> （协议原文用词是 *should*）。也就是说：**媒体字节本来就完整送到了你设备上**，
> 官方客户端只是"自愿"把保存按钮藏了。
>
> 两种方法都不做转发，因此不触发服务器拒绝：
> - **①** 解密已落盘的加密缓存（没破解服务器，只是把本机文件还原）
> - **②** 用你自己的账号读消息并下载（等同你自己在客户端里能做的操作）

---

## 快速开始

```cmd
git clone https://github.com/yunyiss/tg-picker.git
cd tg-picker
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

然后双击 **`run.cmd`** 启动，在模式选择界面选一个：

| 我想…… | 选择模式 | 说明 |
|---|---|---|
| 挑选我**已经在 Telegram 里看过**的图 | **本地缓存模式** | 首次自动探测 `tdata`，也可手动选；**无需登录任何东西** |
| 挑**没缓存过**的内容（历史消息等） | **API 模式** | 需先申请 api_id / api_hash（见第三节） |

> **要求**：Python 3.11+（实测于 3.13）；桌面环境需有 Tk（Windows 官方安装包自带）。

---

## 一、环境与依赖

| 依赖 | 用途 | 装后体积 |
|---|---|---|
| `Pillow` | 解码/缩放图片、GUI 显示 | ~15 MB |
| `pycryptodome` | AES 解密 tdata 缓存 | ~7 MB |
| `imageio-ffmpeg` | 抽视频首帧（自带静态 ffmpeg，**无需系统装 ffmpeg**） | ~84 MB |
| `telethon` | 仅在线挑选器（方法②）需要 | ~13 MB |

```cmd
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

> 只用本地缓存模式（方法①）的话，可以不要 `telethon`——把 `requirements.txt`
> 里那一行删掉即可，省约 13 MB。统一入口**按需延迟加载**：选本地缓存模式时
> 不会拉起 `telethon`，选 API 模式时不会拉起 tdata 解密链。

---

## 二、本地缓存模式（推荐）

**直接读取 Telegram Desktop 的缓存**，打开就能看到你在 Telegram 里看过的图片/视频，
挑中哪个才保存哪个——不需要先用别的工具批量导出。

### 使用

1. 双击 **`run.cmd`**，在模式选择界面点 **「本地缓存模式」**
2. 确认 `tdata 目录`（会自动探测官方安装位置与便携版常见位置，也可点「浏览」手动选择）；
   若设过 Telegram 的**锁定密码**则填上
3. **「输出类型」**默认全勾 9 种格式（mp4 / webm / avi / mkv / mov / jpg / png / gif / webp），
   左侧 **「全选」** 可一键全勾/全取消，单个勾选变化时它会实时变为**半选**；未勾选的格式
   **不会被扫描识别**（不解密、不出缩略图、不进本次结果）——只扫 jpg 时就只输出 jpg。
   其它格式**已有的索引与缩略图会保留**，因此随时切回「全部」都无需重扫（仍是秒级）；
   要回收这部分磁盘空间，点 **「清理缓存」**。
   选 **「保存内容」**（全部 / 图片 / 视频）决定预览显示与保存的范围；**「性能档位」**
   （保守 1 线程 / 均衡推荐 / 极速满核）控制**扫描与缩略图的并发线程数**，启动时按本机硬件
   自动匹配推荐档位（低配设备会被自动钳制，不会跑满核）；冷扫描实测可由 12.6s 降到 4.8s
4. 点 **「开始扫描」**——**打开时不自动扫描**（避免一进去就全量解密）；首次约 5–13 秒
   （生成缩略图，视档位与机器而定），之后约 0.6–1.2 秒（增量复用索引）
5. 在缩略图墙上挑选：
   - **单击** 选中（变蓝打勾），再点取消
   - **Shift + 单击** 范围连选
   - **双击** 把这一条**保存**到「保存到」目录（会先弹窗确认；保存后状态栏给出完整路径）
   - **Ctrl+A** 全选当前筛选结果 / **Esc** 清空
6. 选好「保存到」目录（可点 **「打开目录」** 用资源管理器打开，失败时自动回退为复制路径到
   剪贴板；可勾**按日期分文件夹**）→ 点 **「保存选中」**

### 安全边界

- **只读 `tdata`**：绝不修改、绝不删除其中任何字节（已验证读取前后文件修改时间不变）
- **保存前不写出任何文件**；保存只写入你指定的输出目录
- 界面里**没有"移动"选项**，避免误动缓存
- 解密内核为 [tg-scoop](https://github.com/GarrettFynn/tg-scoop)（MIT）的
  内置副本，已从本机缓存成功解出数千个媒体、失败 0 个

### 提示

- 缓存里只有**你完整看过/播放过**的媒体；只瞥一眼的可能不完整，会显示"无预览"
- 想看最新内容，建议**先退出 Telegram** 再点「重新扫描」，避免读到写入中的文件
- 缓存文件变多/变小后，点「重新扫描」（会丢弃索引，重新解密一遍）
- 缩略图缓存变大占地方时，点 **「清理缓存」**：只删缩略图/索引/抽帧临时文件
  （会显示释放了多少空间），下次自动重建；**你的 tdata 与已保存的媒体不受影响**

---

## 三、API 模式（需要凭据）

通过 Telegram API 按**群/频道**在线浏览缩略图并挑选下载。
适合**缓存里没有**的内容（例如很久以前的消息、你没在客户端里翻到过的媒体）。

### 申请 api_id / api_hash（一次，免费）

1. 打开 https://my.telegram.org ，用手机号登录（**验证码发到 Telegram App 里**，不是短信）
2. 进 **API development tools** → 填 App title / Short name（5–32 位字母数字）→ 提交
3. 记下 **api_id**（数字）与 **api_hash**（32 位字符串）

> 若提交报 `ERROR`：先关掉广告拦截插件或用无痕窗口、把 URL 填 `https://example.com`、
> Platform 选 Desktop、Short name 保证 5 位以上纯字母数字，再提交。

### 使用

1. 双击 `run.cmd`，在模式选择界面点 **「API 模式」**；填 api_id / api_hash / 手机号（`+8613800000000` 格式）→「登录 / 连接」
2. 在 Telegram App 里收验证码，填到弹出的「验证码/密码」行（两步验证会再问一次密码）
3. 填群/频道（`@用户名`、`t.me` 链接、邀请链接、数字 ID）→「加载媒体」
4. 单击选中 / **双击 = 先弹窗确认，再把这一张保存下来**（保存路径见下方日志）→「保存选中」

### 注意

- 私密频道需要你的账号**已是成员**；邀请链接会自动尝试加入
- 内置温和控速与 FloodWait 重试，仍建议不要短时间狂拉数千条
- `tg_picker_session.session` 等同于登录凭证，**不要拷贝给别人**；api_hash 也不要外发。
  这两个文件（以及 `config.json` 里的手机号 / 代理串）都**未加密**保存在数据目录里：
  POSIX 上写入后会把权限收紧到 `0600`（会话文件在启动时与每次登录成功后各收一次）。
  **Windows 上 `os.chmod` 只能切换只读位、无法限制其它用户**，所以 Windows 下请依赖数据目录自身的
  ACL（例如选「用户目录」存放，或用系统权限把该目录限制为仅你可访问）。

---

## 四、数据目录与运行时产物

**运行时产物：写入「数据目录」（不入版本库）**：

首次启动会让您选择数据存放位置（删掉该目录即可清除全部痕迹）：

- **便携**（推荐）：程序旁边的 `data/` 文件夹——删掉程序目录即清除全部痕迹；
- **用户目录**：Windows `%APPDATA%\tg-picker`、macOS `~/Library/Application Support/tg-picker`、
  Linux `~/.local/share/tg-picker`——移动/升级程序时不丢配置。

| 路径（在数据目录下） | 说明 |
|---|---|
| `cache_thumbs/` | 缩略图缓存（可删，会自动重建） |
| `cache_index.json` | 缓存索引（删掉后会重新解密一遍） |
| `tmp_video/` | 视频抽帧临时目录（自动清理） |
| `cache_config.json` | 记住上次的路径与偏好 |
| `language.json` | 语言偏好（两个工具共享） |
| `logs/` | 启动与报错日志（无控制台启动时由程序写入，打不开工具时先看这里） |
| `tg_picker_session.session`、`config.json` | 在线挑选器的会话与凭据（**勿外传**） |

> 位置选择记录在**程序目录**旁的 `app_location.json`；程序目录不可写时便携模式自动回退用户目录。

---

## 五、合规提醒

本工具只做**你自己有权访问的内容**的本地读取与保存：不破解服务器、
不绕过 Telegram 的服务端限制、不托管内容、不做转发。
缓存挑选器只提取**已经缓存到你自己硬盘上**的数据；
在线挑选器只用你自己的账号读取你本就能看到的内容。
请遵守所在地区法律与内容所有者设定的规则。

---

## 六、多语言（i18n）

两个界面都内置**中文 / 英文**双语，**默认中文**。右上角有 `中文 ｜ English`
分段按钮，点击后**整个界面立即切换**（按钮、标签、排序下拉、状态栏、各类对话框
都会实时更新），不需要重启。

### 语言偏好存在哪

语言偏好保存在**数据目录**下的 **`language.json`**（见第四节；便携模式下即程序旁的 `data/`）：

```json
{ "lang": "zh" }
```

它是两个工具**共享**的——在缓存挑选器里切到英文，再打开在线挑选器也是英文。
该文件属运行时本地配置，已加入 `.gitignore`，不进版本库；删除后回到默认中文。

---

## 七、开发者文档

目录结构、文件说明、解密内核的来源与边界、多语言实现（资源文件格式 / 新增语言）、
测试与打包发布、代码风格等**面向开发者**的内容，见
[DEVELOPMENT.md](DEVELOPMENT.md)（英文版 [DEVELOPMENT.en.md](DEVELOPMENT.en.md)）。

---

## 八、许可证

本项目采用 **MIT License**，全文见 [LICENSE](LICENSE)。

- 内嵌的解密内核 `_vendor/tg_scoop/` 来自
  [GarrettFynn/tg-scoop](https://github.com/GarrettFynn/tg-scoop)（MIT），
  其版权声明与许可文本随附于 `_vendor/tg_scoop/LICENSE`；
- [LICENSE](LICENSE) 中另含第三方代码标注与免责声明。

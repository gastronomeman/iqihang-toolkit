# iqihang-toolkit

通过本地网页控制台或命令行，把爱启航已购课程批量下载为 MP4。

**使用范围**：本工具需要登录你自己的爱启航账号，仅支持播放或下载该账号已购买且有权访问的课程。工具不会破解课程，也不会绕过登录、付费或课程访问限制。

本项目借鉴自 [Tony15246/iqihang-cli](https://github.com/Tony15246/iqihang-cli)，在此基础上加入了本地网页控制台和批量下载管理。

## 快速开始

准备好 Python 3 和 FFmpeg。在终端执行以下命令。

```bash
git clone https://github.com/gastronomeman/iqihang-toolkit.git
cd iqihang-toolkit
python -m pip install -r requirements.txt
python webui.py
```

1. 打开 [本地下载控制台](http://127.0.0.1:8765)。
2. 在 **下载设置 → 账号** 填写爱启航手机号和密码。如果页面提示未找到 FFmpeg，请在 **FFmpeg 路径** 一栏填写可执行文件的路径。
3. 选择保存目录，点击 **保存设置**。保存目录留空时，视频会下载到启动程序时的目录。
4. 选择课程，展开章节并勾选课时，点击 **开始下载**。下载时可查看进度，也可暂停、继续或取消。

## 命令行用法

如果已经在网页控制台保存了设置，可以直接运行以下命令。

```bash
python cli.py -d
```

按提示选择课程和课时，选好后就会开始下载。

也可以在项目根目录手动创建 `config.json`，填写自己的账号和可执行文件路径。

```json
{
  "phone": "你的手机号",
  "password": "你的密码",
  "ffmpeg_path": "C:/tools/ffmpeg/bin/ffmpeg.exe"
}
```

FFmpeg 已加入系统 PATH 时，`ffmpeg_path` 可留空。账号密码保存在本地的 `config.json`，请勿分享此文件。

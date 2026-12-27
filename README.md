# iqihang-toolkit

爱启航已购课程播放与下载工具，提供命令行和本地网页控制台。

## 项目来源

本项目借鉴了 Tony15246 的 `iqihang-cli`，参考了原项目的课程访问和命令行操作方式，并在此基础上加入了本地网页控制台和批量下载管理。原项目见 [Tony15246/iqihang-cli](https://github.com/Tony15246/iqihang-cli)。

## 使用方法

从项目根目录运行以下命令。先安装 FFmpeg。如需从命令行播放课程，再安装 mpv。账号和工具路径可以在下方的网页控制台保存，也可以在项目根目录手动填写 `config.json`。此文件包含账号密码，仅保存在本地。

``` json
{
    "phone": "xxxxxxxxxxx",
    "password": "xxxxxxxx",
    "mpv_path": "/your/path/to/mpv",
    "ffmpeg_path": "/your/path/to/ffmpeg"
}
```
使用如下命令安装依赖
```
pip install -r requirements.txt
```
使用如下命令运行脚本
```
python test.py
```

## 本地网页控制台

安装依赖后，运行 `python webui.py`，在浏览器打开 [本地下载控制台](http://127.0.0.1:8765)。初次使用可在「下载设置」的「账号」中填写手机号和密码，在「播放器和下载工具」中填写 FFmpeg 和 mpv 路径。点击「保存设置」后会写入项目的 `config.json`。账号输入框留空时保留已保存的值。

选中课程后，可以展开章节目录并勾选课时。页面支持设置并发、暂停、继续和取消下载。

在「下载设置」中点击「浏览…」可用系统窗口选择本机文件夹，也可以直接输入 SMB 路径。点击「保存设置」应用修改。留空下载目录时，文件保存到启动程序时的当前目录。

## 代码结构

- `test.py` 和 `webui.py` 分别是命令行和网页控制台的启动入口。
- `iqihang/cli.py` 负责命令行交互，`iqihang/client.py` 负责登录、课程目录和原有课程接口。
- `iqihang/download.py` 负责下载与 FFmpeg 合成，`iqihang/manager.py` 管理网页端的批量任务、进度和取消。
- `iqihang/server.py` 提供本地 HTTP 接口，`iqihang/config.py` 负责配置读写，`iqihang/desktop.py` 封装桌面交互。

## 回归测试

```
python -m unittest discover -s tests -v
```

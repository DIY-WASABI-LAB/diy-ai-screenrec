# DIY-AI 录屏工作台（ScreenRec）

> Windows 本地录屏工作台：全屏/窗口/区域录制，系统声 + 麦克风，竖屏 9:16 成片，可选本地模型装载器 ASR 字幕。

官网：https://jiemoai.work/

## 功能

- 托盘常驻、录制画面与画幅构图（横屏 16:9 / 竖屏 9:16 / 自定义）
- 系统声音与麦克风混音
- 独立工作区与输出可靠性保障
- AI 字幕：调用本地模型装载器识别与翻译（可选）
- 版本：2.5.7.0

## 构建

- 需要完整 Python 3.13（含 Tcl/Tk）；运行 `build.py` 使用 PyInstaller 打包（`录屏工作台.spec` 由构建脚本自动生成，不入库）
- 运行期会在程序目录或 `%LOCALAPPDATA%\录屏工作台` 生成 `config.json`，不要提交个人配置

## 许可

有限源代码许可（源代码可见、非开源）：允许个人学习与本地非商业使用；禁止再分发、商用或修改后发布。详见 [LICENSE.txt](LICENSE.txt)。

第三方组件（Python、Tcl/Tk、tkinterdnd2、mss、SoundCard、NumPy、Pillow、PyInstaller、ImageIO-FFmpeg、FFmpeg GPLv3 等）适用各自许可，详见 `第三方与许可.txt`。
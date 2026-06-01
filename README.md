# YT Deutsch — YouTube 德语视频 → 双语字幕学习工具

自动下载 YouTube 德语视频，Whisper 听写 + DeepSeek AI 翻译，生成带 AI 语法讲解的本地播放器。

## 功能

- 🎬 自动下载 YouTube 视频 + 音频
- 🎤 faster-whisper 德语听写（支持 GPU 加速）
- 🌐 DeepSeek API 逐句翻译 + 单词表
- 🤖 AI 语法讲解（时态、从句、搭配、场景）
- 📖 点单词查释义 + 生词本 + Anki 导出
- 📺 离线 HTML 播放器，左右分屏，快捷键操作

## 依赖

```
pip install yt-dlp faster-whisper openai python-dotenv srt
```

需要 ffmpeg 在 PATH 中，以及 DeepSeek API Key。

## 用法

```bash
python yt_deutsch.py "YouTube链接" --model medium
```

GPU 加速（需 CUDA 12.x）：
```bash
python yt_deutsch.py "YouTube链接" --model large-v3
```

## 输出

```
output/<视频标题>/
├── player.html      # 本地播放器（双击打开）
├── bilingual.srt    # 双语字幕（VLC/ PotPlayer）
├── subtitles.json   # 结构化字幕数据
└── video.mp4        # 下载的视频
```

## 快捷键

| 键 | 功能 |
|---|---|
| Space | 暂停/播放 |
| ← → | 跳转 ±5s |
| R | 复读当前句 |
| Esc | 关闭弹窗 |

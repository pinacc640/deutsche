#!/usr/bin/env python3
"""
yt_deutsch.py — YouTube 德语视频 -> 双语字幕学习工具 (本地播放)

用法:
  python yt_deutsch.py <YouTube-URL> [--model tiny|base|small|medium|large-v3]
                           [--device cpu|cuda] [--no-video]

流程:
  1. yt-dlp 下载视频 + 音频
  2. faster-whisper 德语听写
  3. DeepSeek API 逐句翻译
  4. 输出 双语SRT + 本地HTML播放器 + JSON

依赖:
  pip install yt-dlp faster-whisper openai python-dotenv srt
  需要 ffmpeg 在 PATH 中
  需要设置 DEEPSEEK_API_KEY (通过 .env 或系统环境变量)
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

# ── 加载 .env ──────────────────────────────────────────────────────────
load_dotenv()
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
if not DEEPSEEK_API_KEY:
    print("[ERROR] 未设置 DEEPSEEK_API_KEY")
    print("   创建 .env 文件，写入: DEEPSEEK_API_KEY=sk-your-key-here")
    sys.exit(1)


def parse_args():
    parser = argparse.ArgumentParser(
        description="YouTube 德语视频 -> 双语字幕 (Whisper + DeepSeek)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python yt_deutsch.py https://youtube.com/watch?v=xxxx
  python yt_deutsch.py https://youtu.be/xxxx --model medium
  python yt_deutsch.py https://youtube.com/watch?v=xxxx --no-video
        """,
    )
    parser.add_argument("url", help="YouTube 视频链接")
    parser.add_argument("--model", default="large-v3",
                        choices=["tiny", "base", "small", "medium", "large-v3", "large-v2"],
                        help="Whisper 模型 (默认: large-v3)")
    parser.add_argument("--device", default="auto",
                        choices=["auto", "cpu", "cuda"],
                        help="计算设备 (默认: auto = cuda if available)")
    parser.add_argument("--output-dir", default=None,
                        help="输出目录 (默认: ./output/<视频标题>)")
    parser.add_argument("--no-video", action="store_true",
                        help="跳过下载视频，只生成字幕文件")
    parser.add_argument("--cookies", default=None,
                        help="yt-dlp cookies参数，如: chrome 或 firefox 或 cookies.txt路径")
    return parser.parse_args()


def find_ffmpeg():
    """找 ffmpeg 路径，含常见位置兜底"""
    candidates = [
        "ffmpeg",
        r"C:\Users\31056\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg.Essentials_Microsoft.WinGet.Source_8wekyb3d8bbwe\ffmpeg-8.1.1-essentials_build\bin\ffmpeg.exe",
        r"C:\Program Files\FFmpeg\bin\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ]
    for exe in candidates:
        try:
            subprocess.run([exe, "-version"], capture_output=True, check=True)
            if exe != "ffmpeg":
                os.environ["PATH"] = str(Path(exe).parent) + os.pathsep + os.environ.get("PATH", "")
            return exe
        except (FileNotFoundError, subprocess.CalledProcessError):
            continue
    print("[ERROR] 未找到 ffmpeg，请安装: winget install FFmpeg")
    print("   或手动下载: https://www.gyan.dev/ffmpeg/builds/")
    sys.exit(1)


def sanitize_filename(name):
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()[:80]


def get_video_title(url, cookies_arg=None):
    try:
        cmd = ["yt-dlp", "--print", "title"]
        if cookies_arg:
            cmd.extend(["--cookies-from-browser", cookies_arg])
        else:
            cmd.extend(["--extractor-args", "youtube:player_client=android,web"])
        cmd.append(url)
        r = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
        return r.stdout.strip()
    except Exception:
        return "untitled"


def download_media(url, output_dir, no_video=False, cookies_arg=None):
    """下载视频(mp4)和音频(wav)"""
    print("\n[DOWNLOAD] 下载中...")
    yt_base = ["yt-dlp"]
    if cookies_arg:
        yt_base.extend(["--cookies-from-browser", cookies_arg])
    else:
        yt_base.extend(["--extractor-args", "youtube:player_client=android,web"])

    if not no_video:
        video_path = output_dir / "video.mp4"
        print("   [video] 下载视频...")
        try:
            subprocess.run(yt_base + [
                "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                "-o", str(video_path), url,
            ], check=True)
        except subprocess.CalledProcessError:
            print("   [video] web受限，改用android+360p...")
            subprocess.run([
                "yt-dlp", "--extractor-args", "youtube:player_client=android",
                "-f", "18", "-o", str(video_path), url,
            ], check=True)
        # 处理 yt-dlp 加的后缀
        actual = list(output_dir.glob("video*"))
        video_file = actual[0] if actual else video_path
        print(f"   [OK] 视频: {video_file.name} ({video_file.stat().st_size // 1024 // 1024}MB)")
    else:
        video_file = None
        print("   [skip] --no-video, 跳过下载视频")

    print("   [audio] 下载音频 (16kHz WAV)...")
    try:
        subprocess.run(yt_base + [
            "-x", "--audio-format", "wav", "--audio-quality", "0",
            "--postprocessor-args", "ffmpeg:-ar 16000 -ac 1",
            "-o", str(output_dir / "audio.%(ext)s"), url,
        ], check=True)
    except subprocess.CalledProcessError:
        print("   [audio] web受限，改用android...")
        subprocess.run([
            "yt-dlp", "--extractor-args", "youtube:player_client=android",
            "-x", "--audio-format", "wav", "--audio-quality", "0",
            "--postprocessor-args", "ffmpeg:-ar 16000 -ac 1",
            "-o", str(output_dir / "audio.%(ext)s"), url,
        ], check=True)
    actual = list(output_dir.glob("audio*"))
    audio_file = actual[0] if actual else None
    if audio_file:
        print(f"   [OK] 音频: {audio_file.name}")

    return video_file, audio_file


def transcribe(audio_path, model_name, device):
    print(f"\n[TRANSCRIBE] 德语听写中 (模型: {model_name})...")

    from faster_whisper import WhisperModel
    import ctranslate2

    compute_type = "default"
    if device == "auto":
        if ctranslate2.get_cuda_device_count() > 0:
            device = "cuda"
            compute_type = "float16"
        else:
            device = "cpu"
            compute_type = "int8"
    elif device == "cuda":
        compute_type = "float16"
    elif device == "cpu":
        compute_type = "int8"

    print(f"    -> 使用 {device.upper()}, 精度 {compute_type}")

    model = WhisperModel(
        model_name, device=device, compute_type=compute_type,
        download_root=os.path.expanduser("~/.cache/whisper"),
    )

    segments, info = model.transcribe(
        str(audio_path), language="de",
        beam_size=5, best_of=5,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
    )

    print(f"    -> 检测到语言: {info.language} (概率: {info.language_probability:.1%})")
    result = [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segments]
    print(f"    -> 共 {len(result)} 个片段")
    return result


def merge_segments(segments, max_gap=1.0):
    if not segments:
        return []
    merged = [segments[0].copy()]
    for seg in segments[1:]:
        prev = merged[-1]
        gap = seg["start"] - prev["end"]
        new_text = prev["text"] + " " + seg["text"]
        if gap < max_gap and len(new_text) < 300:
            prev["end"] = seg["end"]
            prev["text"] = new_text
        else:
            merged.append(seg.copy())
    return merged


def translate_batch(texts, client, model="deepseek-chat", batch_size=5):
    translations = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        numbered = "\n".join(f"[{j + 1}] {t}" for j, t in enumerate(batch))
        prompt = (f"Translate the following German sentences into Simplified Chinese.\n"
                  f"Output format: each line starts with [N] followed by the Chinese translation.\n"
                  f"Preserve the [N] numbering exactly.\n\n"
                  f"German:\n{numbered}\n\nChinese translations:")

        for attempt in range(3):
            try:
                resp = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": "专业德译中翻译，准确自然。"},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.1, timeout=30,
                )
                content = resp.choices[0].message.content.strip()
                parsed = {}
                for line in content.split("\n"):
                    m = re.match(r'\[(\d+)\]\s*(.*)', line.strip())
                    if m:
                        parsed[int(m.group(1))] = m.group(2).strip()
                for j in range(len(batch)):
                    if j + 1 in parsed:
                        translations.append(parsed[j + 1])
                    else:
                        print(f"    [WARN] 第 {i + j + 1} 句解析失败，重试...")
                        raise ValueError("parse failed")
                break
            except Exception as e:
                if attempt < 2:
                    print(f"    [WARN] 批次 {i // batch_size + 1} 重试 ({attempt + 1}/3): {e}")
                    time.sleep(2)
                else:
                    print(f"    [ERROR] 批次 {i // batch_size + 1} 失败: {e}")
                    translations.extend([""] * len(batch))

        print(f"    -> 翻译进度: {min(i + batch_size, len(texts))}/{len(texts)}")

    return translations


def translate_segments(segments, api_key):
    print(f"\n[TRANSLATE] 翻译中 (DeepSeek API)...")
    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com/v1")
    texts = [s["text"] for s in segments]
    translations = translate_batch(texts, client)
    for seg, cn in zip(segments, translations):
        seg["cn"] = cn
    return segments


def build_glossary(segments, api_key):
    """
    从字幕中提取所有德语单词，用 DeepSeek 批量翻译，
    返回 {word: 中文释义} 字典。
    """
    print(f"\n[GLOSSARY] 生成单词表...")

    words = set()
    for seg in segments:
        # 提取字母单词，去标点，小写
        for w in re.findall(r"[a-zA-Z\xc4\xd6\xdc\xdf\xe4\xf6\xfc\xdf]+", seg["text"]):
            w = w.lower()
            if len(w) > 1:  # 过滤单字母
                words.add(w)

    if not words:
        print("    -> 无有效单词")
        return {}

    word_list = sorted(words)
    print(f"    -> 共 {len(word_list)} 个唯一单词")

    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com/v1")

    # 每批 50 个单词
    batch_size = 50
    glossary = {}

    for i in range(0, len(word_list), batch_size):
        batch = word_list[i:i + batch_size]
        numbered = "\n".join(f"[{j + 1}] {w}" for j, w in enumerate(batch))
        prompt = (f"Translate each German word into Simplified Chinese. "
                  f"For compound words, show the breakdown.\n"
                  f"Output each line as: [N] 中文释义\n\n"
                  f"Words:\n{numbered}\n\nTranslations:")

        for attempt in range(3):
            try:
                resp = client.chat.completions.create(
                    model="deepseek-chat",
                    messages=[
                        {"role": "system", "content": "专业德译中词典。输出简短精确的释义。"},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.0, timeout=30,
                )
                content = resp.choices[0].message.content.strip()
                parsed = {}
                for line in content.split("\n"):
                    m = re.match(r'\[(\d+)\]\s*(.*)', line.strip())
                    if m:
                        parsed[int(m.group(1))] = m.group(2).strip()
                for j in range(len(batch)):
                    if j + 1 in parsed:
                        glossary[batch[j]] = parsed[j + 1]
                    else:
                        glossary[batch[j]] = ""
                break
            except Exception as e:
                if attempt < 2:
                    print(f"    [WARN] 单词批次重试 ({attempt + 1}/3): {e}")
                    time.sleep(2)
                else:
                    for w in batch:
                        glossary[w] = ""

        print(f"    -> 单词进度: {min(i + batch_size, len(word_list))}/{len(word_list)}")

    print(f"    -> 单词表完成: {len(glossary)} 词")
    return glossary


def generate_explanations(segments, api_key):
    """
    为每句字幕生成 AI 语法讲解，供播放器使用。
    返回 [{de, cn, explanation}]，explanation 是纯文本讲解。
    """
    print(f"\n[AI] 生成语法讲解...")
    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com/v1")
    batch_size = 3  # 每批3句，因为讲解比较长

    for i in range(0, len(segments), batch_size):
        batch = segments[i:i + batch_size]
        # 拆成编号列表
        items = "\n---\n".join(
            f"[{j + 1}] 德语: {s['text']}\n    中文: {s.get('cn', '')}"
            for j, s in enumerate(batch)
        )
        prompt = (
            "为下面的德语学习者提供每句的语法讲解，用中文。\n"
            "格式: [N] 讲解\n\n"
            "每句讲解包含：\n"
            "1. 这句的语法要点（时态、语态、从句结构等）\n"
            "2. 值得注意的词汇搭配\n"
            "3. 直译和自然中文的差异（如果有）\n"
            "4. 这句在日常德语中的使用场景\n\n"
            "每句讲解控制在 3-5 行，简洁有用。\n\n"
            f"句子:\n{items}\n\n讲解:"
        )

        for attempt in range(3):
            try:
                resp = client.chat.completions.create(
                    model="deepseek-chat",
                    messages=[
                        {"role": "system", "content": "你是德语语法专家，专门用中文给中国学习者讲解德语语法。"},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.2, timeout=30,
                )
                content = resp.choices[0].message.content.strip()
                # 解析 [N] 格式
                parsed = {}
                for line in content.split("\n"):
                    m = re.match(r'\[(\d+)\]\s*(.*)', line.strip())
                    if m:
                        n = int(m.group(1))
                        if n not in parsed:
                            parsed[n] = []
                        parsed[n].append(m.group(2).strip())
                    else:
                        # 续上一句
                        for n in parsed:
                            if line.strip():
                                parsed[n].append(line.strip())

                for j, s in enumerate(batch):
                    n = j + 1
                    if n in parsed:
                        s["explanation"] = "\n".join(parsed[n])
                    else:
                        s["explanation"] = ""
                break
            except Exception as e:
                if attempt < 2:
                    print(f"    [WARN] 讲解批次重试 ({attempt + 1}/3): {e}")
                    time.sleep(2)
                else:
                    for s in batch:
                        s["explanation"] = ""

        print(f"    -> AI讲解进度: {min(i + batch_size, len(segments))}/{len(segments)}")

    explained = sum(1 for s in segments if s.get("explanation"))
    print(f"    -> {explained}/{len(segments)} 句已生成讲解")
    return segments


def fmt_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def export_srt(segments, path):
    print(f"\n[SAVE] 导出双语 SRT...")
    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(str(i))
        lines.append(f"{fmt_time(seg['start'])} --> {fmt_time(seg['end'])}")
        lines.append(seg["text"])
        lines.append(seg.get("cn", ""))
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"    -> {path}")


def export_json(segments, path):
    path.write_text(json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"    -> {path}")


def export_html(segments, path, video_path, video_title, glossary=None):
    """
    本地 HTML 播放器 + 德语学习工具
    - 50/50 左右布局
    - 点单词弹出中文释义
    - 生词本积累 + CSV 导出到 Anki
    - AI 语法讲解：每句预生成，点击查看
    - 快捷键: Space/R/箭头
    """
    safe_title = video_title.replace("\\", "\\\\").replace("'", "\\'")
    video_filename = Path(video_path).name if video_path else ""
    # 清理 explanation 中的特殊字符防止 JS 错误
    for seg in segments:
        if "explanation" in seg and seg["explanation"]:
            seg["explanation"] = seg["explanation"].replace("\\", "\\\\").replace("'", "\\'").replace("`", "\\`")
        else:
            seg["explanation"] = ""
    subs_json = json.dumps(segments, ensure_ascii=False)
    gloss_json = json.dumps(glossary or {}, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{safe_title} - 双语字幕学习</title>
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
html, body {{ height: 100%%; background: #0f0f0f; color: #e0e0e0; font-family: -apple-system, 'Segoe UI', 'Noto Sans SC', 'PingFang SC', sans-serif; }}
.header {{ padding: 10px 20px; text-align: center; border-bottom: 1px solid #2a2a2a; }}
.header h1 {{ font-size: 0.95rem; font-weight: 500; color: #ccc; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.main {{ display: flex; height: calc(100vh - 43px); }}
.col-video {{ flex: 0 0 50%%; display: flex; flex-direction: column; }}
video {{ width: 100%%; display: block; background: #000; max-height: calc(100vh - 100px); }}
.controls {{ display: flex; gap: 4px; padding: 6px 10px; flex-wrap: wrap; align-items: center; background: #1a1a1a; }}
.controls button {{ background: #333; color: #ccc; border: none; padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 0.78rem; }}
.controls button:hover {{ background: #444; color: #fff; }}
.controls label {{ font-size: 0.72rem; color: #888; display: flex; align-items: center; gap: 4px; }}
.controls input[type="range"] {{ width: 50px; accent-color: #ffd700; }}
.hint {{ margin-left: auto; font-size: 0.65rem; color: #555; }}

.col-sub {{ flex: 1; display: flex; flex-direction: column; overflow: hidden; background: #151515; border-left: 1px solid #2a2a2a; }}

/* 字幕列表区域 */
#subList {{ flex: 1; overflow-y: auto; padding: 8px 12px; }}
.sub-line {{ padding: 8px 12px; margin-bottom: 3px; border-radius: 6px; cursor: pointer; border-left: 3px solid transparent; transition: all 0.12s; }}
.sub-line:hover {{ background: #1e1e1e; }}
.sub-line.active {{ background: #1a2a2a; border-left-color: #ffd700; }}
.sub-line .time {{ font-size: 0.65rem; color: #555; margin-bottom: 3px; }}
.sub-line .de {{ font-size: 0.95rem; color: #4fc3f7; line-height: 1.6; }}
.sub-line .de .dw {{ cursor: pointer; border-bottom: 1px solid transparent; transition: all 0.1s; }}
.sub-line .de .dw:hover {{ border-bottom-color: #ffd700; background: rgba(255,215,0,0.1); border-radius: 2px; }}
.sub-line .cn {{ font-size: 0.85rem; color: #ffd700; opacity: 0.8; line-height: 1.5; margin-top: 1px; }}
.sub-line.active .de {{ color: #fff; font-weight: 500; }}
.sub-line.active .cn {{ opacity: 1; }}

.sub-line .ai-btn {{
  float: right; font-size: 0.65rem; background: #2a3a3a; color: #88ccff;
  border: 1px solid #3a5a5a; border-radius: 4px; padding: 1px 8px;
  cursor: pointer; opacity: 0; transition: opacity 0.2s;
}}
.sub-line:hover .ai-btn {{ opacity: 1; }}
.sub-line.active .ai-btn {{ opacity: 1; background: #1a4a5a; border-color: #4fc3f7; }}
.sub-line .ai-btn:hover {{ background: #2a6a7a; color: #fff; }}

/* AI 讲解弹窗 */
#aiModal {{
  position: fixed; z-index: 1000; display: none;
  top: 0; left: 0; width: 100%; height: 100%;
  background: rgba(0,0,0,0.6);
  justify-content: center; align-items: center;
}}
#aiModal .modal-box {{
  background: #1a1a1a; border: 1px solid #444; border-radius: 12px;
  width: 90%; max-width: 600px; max-height: 80vh; overflow-y: auto;
  padding: 24px; position: relative;
}}
#aiModal .modal-close {{
  position: absolute; top: 12px; right: 16px;
  color: #666; cursor: pointer; font-size: 1.2rem;
}}
#aiModal .modal-close:hover {{ color: #fff; }}
#aiModal .modal-de {{ color: #4fc3f7; font-size: 1rem; margin-bottom: 4px; }}
#aiModal .modal-cn {{ color: #ffd700; font-size: 0.9rem; margin-bottom: 12px; }}
#aiModal .modal-exp {{ color: #ddd; font-size: 0.88rem; line-height: 1.7; white-space: pre-wrap; }}

/* 单词弹出提示 */
#tooltip {{
  position: fixed; z-index: 999;
  background: #2a2a2a; border: 1px solid #444;
  border-radius: 8px; padding: 10px 14px;
  min-width: 160px; max-width: 280px;
  box-shadow: 0 8px 24px rgba(0,0,0,0.6);
  pointer-events: auto;
  display: none;
}}
#tooltip .tt-word {{ font-size: 1rem; color: #4fc3f7; font-weight: 600; }}
#tooltip .tt-meaning {{ font-size: 0.9rem; color: #ffd700; margin-top: 2px; }}
#tooltip .tt-save {{
  margin-top: 6px; background: #ffd700; color: #000;
  border: none; padding: 3px 10px; border-radius: 4px;
  font-size: 0.75rem; cursor: pointer;
}}
#tooltip .tt-save:hover {{ background: #ffe44d; }}
#tooltip .tt-close {{
  position: absolute; top: 4px; right: 8px;
  color: #666; cursor: pointer; font-size: 0.8rem;
}}

/* 生词面板 */
#vocabPanel {{
  border-top: 1px solid #2a2a2a; background: #121212;
  max-height: 200px; overflow-y: auto;
  transition: max-height 0.2s;
}}
#vocabPanel.collapsed {{ max-height: 32px; overflow: hidden; }}
.vp-header {{
  display: flex; justify-content: space-between; align-items: center;
  padding: 6px 12px; font-size: 0.78rem; color: #888;
  cursor: pointer; user-select: none;
}}
.vp-header:hover {{ color: #ccc; }}
.vp-count {{ color: #ffd700; }}
.vp-actions {{ display: flex; gap: 6px; }}
.vp-actions button {{
  background: none; border: 1px solid #444; color: #aaa;
  padding: 2px 8px; border-radius: 4px; font-size: 0.7rem; cursor: pointer;
}}
.vp-actions button:hover {{ border-color: #ffd700; color: #ffd700; }}
.vp-list {{ padding: 4px 12px 8px; }}
.vp-word {{
  display: inline-flex; align-items: center; gap: 6px;
  background: #1e1e1e; border-radius: 4px;
  padding: 2px 8px; margin: 2px 4px 2px 0; font-size: 0.78rem;
}}
.vp-word .vw-de {{ color: #4fc3f7; }}
.vp-word .vw-cn {{ color: #aaa; }}
.vp-word .vw-del {{ color: #555; cursor: pointer; font-size: 0.7rem; }}
.vp-word .vw-del:hover {{ color: #ff5252; }}

@media (max-width: 768px) {{
  .main {{ flex-direction: column; height: auto; }}
  .col-video {{ flex: none; }}
  video {{ max-height: 40vh; }}
  .col-sub {{ border-left: none; }}
}}
</style>
</head>
<body>
<div class="header"><h1>{safe_title}</h1></div>
<div class="main">
<div class="col-video">
<video id="video" controls preload="auto">
  <source src="{video_filename}" type="video/mp4">
</video>
<div class="controls">
  <button id="btn-play" onclick="togglePlay()">II</button>
  <button onclick="skipSec(-10)">-10s</button>
  <button onclick="skipSec(10)">+10s</button>
  <button onclick="repeatCurrent()">R 复读</button>
  <label>速 <input type="range" id="speed" min="0.25" max="2" step="0.05" value="1" oninput="setSpd(this.value)">
  <span id="spdLabel">1.0</span></label>
  <span class="hint">Space暂停 | R复读 | 点词查译</span>
</div>
</div>

<div class="col-sub">
  <div id="subList"></div>
  <div id="vocabPanel">
    <div class="vp-header" onclick="toggleVocab()">
      <span>生词本 (<span class="vp-count" id="vocabCount">0</span>)</span>
      <span class="vp-actions">
        <button onclick="event.stopPropagation();exportAnki()">Anki CSV</button>
        <button onclick="event.stopPropagation();clearVocab()">清空</button>
        <span id="vpToggle">▲</span>
      </span>
    </div>
    <div class="vp-list" id="vocabList"></div>
  </div>
</div>
</div>

<div id="aiModal">
  <div class="modal-box">
    <span class="modal-close" onclick="hideExplain()">x</span>
    <div class="modal-de" id="modalDe"></div>
    <div class="modal-cn" id="modalCn"></div>
    <hr style="border-color:#333; margin:10px 0;">
    <div class="modal-exp" id="modalExp"></div>
  </div>
</div>

<div id="tooltip">
  <span class="tt-close" onclick="hideTooltip()">x</span>
  <div class="tt-word" id="ttWord"></div>
  <div class="tt-meaning" id="ttMeaning"></div>
  <button class="tt-save" id="ttSaveBtn" onclick="saveWord()">+ 加入生词本</button>
</div>

<script>
var SUBS_DATA = {subs_json};
var GLOSSARY = {gloss_json};
var video = document.getElementById('video');
var curIdx = -1;
var activeWord = null;
var vocab = JSON.parse(localStorage.getItem('yt_deutsch_vocab') || '[]');

function render() {{
  var c = document.getElementById('subList');
  SUBS_DATA.forEach(function(s, i) {{
    var d = document.createElement('div');
    d.className = 'sub-line';
    d.dataset.idx = i;
    // 把德语原文拆成一个个单词 span
    var deHtml = '';
    var words = s.text.split(/(\\s+)/);
    words.forEach(function(w) {{
      if (w.trim() === '') {{ deHtml += w; return; }}
      var clean = w.replace(/[^a-zA-Z\\xc4\\xd6\\xdc\\xdf\\xe4\\xf6\\xfc]+/g, '').toLowerCase();
      if (clean && GLOSSARY[clean] !== undefined) {{
        deHtml += '<span class="dw" data-word="' + clean + '" onclick="event.stopPropagation();showWord(this)">' + esc(w) + '</span>';
      }} else {{
        deHtml += esc(w);
      }}
    }});
    d.innerHTML = '<div class="time">' + fmt(s.start) + ' - ' + fmt(s.end) + '</div>' +
      '<div class="de">' + deHtml + '</div>' +
      '<div class="cn">' + esc(s.cn || '') + '</div>' +
      '<button class="ai-btn" onclick="event.stopPropagation();showExplain(' + i + ')">AI</button>';
    d.onclick = function() {{ video.currentTime = s.start; video.play(); }};
    c.appendChild(d);
  }});
  renderVocab();
}}

function fmt(t) {{ return Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0'); }}
function esc(s) {{ var d = document.createElement('div'); d.textContent = s; return d.innerHTML; }}

function showWord(el) {{
  var word = el.dataset.word;
  var meaning = GLOSSARY[word] || '(未收录)';
  var rect = el.getBoundingClientRect();
  activeWord = word;
  document.getElementById('ttWord').textContent = word;
  document.getElementById('ttMeaning').textContent = meaning;
  var tip = document.getElementById('tooltip');
  tip.style.display = 'block';
  tip.style.left = Math.min(rect.left, window.innerWidth - 300) + 'px';
  tip.style.top = (rect.bottom + 6) + 'px';
  // 检查是否已存在
  var exists = vocab.some(function(v) {{ return v.word === word; }});
  document.getElementById('ttSaveBtn').textContent = exists ? '已在生词本' : '+ 加入生词本';
}}

function hideTooltip() {{
  document.getElementById('tooltip').style.display = 'none';
  activeWord = null;
}}

function saveWord() {{
  if (!activeWord) return;
  if (!vocab.some(function(v) {{ return v.word === activeWord; }})) {{
    vocab.push({{ word: activeWord, meaning: GLOSSARY[activeWord] || '', time: new Date().toISOString() }});
    localStorage.setItem('yt_deutsch_vocab', JSON.stringify(vocab));
    renderVocab();
  }}
  document.getElementById('ttSaveBtn').textContent = '已在生词本';
}}

function renderVocab() {{
  var list = document.getElementById('vocabList');
  list.innerHTML = '';
  vocab.forEach(function(v, i) {{
    var d = document.createElement('span');
    d.className = 'vp-word';
    d.innerHTML = '<span class="vw-de">' + esc(v.word) + '</span> ' +
      '<span class="vw-cn">' + esc(v.meaning) + '</span>' +
      '<span class="vw-del" onclick="event.stopPropagation();removeWord('+i+')">x</span>';
    list.appendChild(d);
  }});
  document.getElementById('vocabCount').textContent = vocab.length;
}}

function removeWord(i) {{
  vocab.splice(i, 1);
  localStorage.setItem('yt_deutsch_vocab', JSON.stringify(vocab));
  renderVocab();
}}

function clearVocab() {{
  if (vocab.length === 0) return;
  vocab = [];
  localStorage.setItem('yt_deutsch_vocab', JSON.stringify(vocab));
  renderVocab();
}}

function exportAnki() {{
  if (vocab.length === 0) return;
  // CSV: 德语,中文释义 (Tab分隔符，Anki默认)
  var csv = '#separator:tab\\n#html:true\\n';
  vocab.forEach(function(v) {{
    csv += v.word + '\\t' + v.meaning + '\\n';
  }});
  var blob = new Blob([csv], {{ type: 'text/csv;charset=utf-8' }});
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'deutsch_vokabeln.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}}

function toggleVocab() {{
  var p = document.getElementById('vocabPanel');
  p.classList.toggle('collapsed');
  document.getElementById('vpToggle').textContent = p.classList.contains('collapsed') ? '▼' : '▲';
}}

function sync() {{
  var t = video.currentTime, idx = -1;
  for (var i = 0; i < SUBS_DATA.length; i++) {{
    if (t >= SUBS_DATA[i].start && t < SUBS_DATA[i].end) {{ idx = i; break; }}
  }}
  if (idx !== curIdx) {{
    curIdx = idx;
    document.querySelectorAll('.sub-line').forEach(function(el) {{
      el.classList.toggle('active', parseInt(el.dataset.idx) === idx);
    }});
    if (idx >= 0) {{
      var el = document.querySelector('.sub-line[data-idx="'+idx+'"]');
      if (el) el.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
    }}
  }}
}}

function togglePlay() {{ video.paused ? video.play() : video.pause(); }}
function skipSec(n) {{ video.currentTime = Math.max(0, video.currentTime + n); }}
function repeatCurrent() {{ if (curIdx>=0) {{ video.currentTime = SUBS_DATA[curIdx].start; video.play(); }} }}
function setSpd(v) {{ video.playbackRate = parseFloat(v); document.getElementById('spdLabel').textContent = v; }}

function showExplain(i) {{
  if (!SUBS_DATA[i] || !SUBS_DATA[i].explanation) {{
    document.getElementById('modalDe').textContent = SUBS_DATA[i] ? SUBS_DATA[i].text : "";
    document.getElementById('modalCn').textContent = SUBS_DATA[i] ? (SUBS_DATA[i].cn || "") : "";
    document.getElementById('modalExp').textContent = "暂无AI讲解";
    document.getElementById('aiModal').style.display = "flex";
    return;
  }}
  document.getElementById('modalDe').textContent = SUBS_DATA[i].text;
  document.getElementById('modalCn').textContent = SUBS_DATA[i].cn || "";
  document.getElementById('modalExp').textContent = SUBS_DATA[i].explanation;
  document.getElementById('aiModal').style.display = "flex";
}}

function hideExplain() {{
  document.getElementById('aiModal').style.display = "none";
}}

document.addEventListener('keydown', function(e) {{
  if (e.target.tagName === 'INPUT') return;
  if (e.code === 'Space') {{ e.preventDefault(); togglePlay(); }}
  else if (e.code === 'ArrowLeft') skipSec(-5);
  else if (e.code === 'ArrowRight') skipSec(5);
  else if (e.code === 'KeyR') repeatCurrent();
  else if (e.code === 'Escape') {{ hideTooltip(); hideExplain(); }}
}});

document.addEventListener('click', function(e) {{
  if (!document.getElementById('tooltip').contains(e.target)) hideTooltip();
}});

video.addEventListener('timeupdate', sync);
video.addEventListener('play', function() {{ document.getElementById('btn-play').textContent = 'II'; }});
video.addEventListener('pause', function() {{ document.getElementById('btn-play').textContent = '>'; }});
render();
</script>
</body>
</html>"""
    path.write_text(html, encoding="utf-8")
    print(f"    -> {path}")


def main():
    # GBK 终端编码修复
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    args = parse_args()

    # 检查 ffmpeg
    find_ffmpeg()

    # 获取视频信息
    print("[SEARCH] 获取视频信息...")
    video_title = get_video_title(args.url, args.cookies)
    print(f"   [TITLE] {video_title}")
    safe_title = sanitize_filename(video_title)

    output_dir = Path(args.output_dir) if args.output_dir else (Path.cwd() / "output" / safe_title)
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"   [DIR] {output_dir}")

    # 1. 下载
    video_file, audio_file = download_media(args.url, output_dir, args.no_video, args.cookies)

    # 2. 听写
    if audio_file and audio_file.exists():
        segments = transcribe(audio_file, args.model, args.device)
    else:
        print("[ERROR] 音频文件未找到")
        sys.exit(1)

    # 3. 合并
    segments = merge_segments(segments, max_gap=0.8)
    print(f"    -> 合并后: {len(segments)} 个片段")

    # 4. 翻译
    segments = translate_segments(segments, DEEPSEEK_API_KEY)

    # 5. 单词表（学习功能）
    glossary = build_glossary(segments, DEEPSEEK_API_KEY)

    # 6. AI 语法讲解
    segments = generate_explanations(segments, DEEPSEEK_API_KEY)

    # 7. 导出
    export_srt(segments, output_dir / "bilingual.srt")
    export_json(segments, output_dir / "subtitles.json")
    export_html(segments, output_dir / "player.html", video_file, video_title, glossary)

    # 8. 清理临时音频
    if audio_file and audio_file.exists():
        audio_file.unlink()
        print("   [CLEAN] 临时音频已清理")

    print(f"\n{'='*50}")
    print("[OK] 全部完成!")
    print(f"   [PLAY]  {output_dir / 'player.html'}")
    print(f"   [SRT]   {output_dir / 'bilingual.srt'}")
    if video_file and video_file.exists():
        print(f"   [VIDEO] {video_file.name} ({video_file.stat().st_size // 1024 // 1024}MB)")
    print(f"   [JSON]  {output_dir / 'subtitles.json'}")
    print(f"{'='*50}")
    print()
    print("打开 player.html，完全本地播放，不需要网络")


if __name__ == "__main__":
    main()









"""只读扫描本地媒体的黑帧、静音和采样峰值。依赖 ffprobe 与 ffmpeg。"""
import argparse
import csv
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


def run(*args):
    proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, errors="replace")
    if proc.returncode:
        raise ValueError(proc.stderr[-400:] or "解码失败")
    return proc


def inspect(path):
    path = str(path.resolve(strict=True))
    if not Path(path).is_file():
        raise ValueError("需要本地媒体文件")
    meta = json.loads(run("ffprobe", "-v", "error", "-show_streams",
                          "-show_format", "-of", "json", path).stdout)
    tracks = meta.get("streams", [])
    videos = [s for s in tracks if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    audio = [s for s in tracks if s.get("codec_type") == "audio"]
    if not videos and not audio:
        raise ValueError("未发现可检测的音视频流")
    print(Path(path).name, meta.get("format", {}).get("duration", "未知时长"), "秒")
    base = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror", "-i", path]
    if videos:
        v = videos[0]
        lines = run(*base, "-map", f"0:{v['index']}", "-vf",
                    "blackdetect=d=0:pix_th=0.1:pic_th=0.98", "-f", "null", "-").stderr
        ranges = re.findall(r"black_start:(\S+) black_end:(\S+)", lines)
        print("  首视频流", v["width"], "×", v["height"], "平均帧率", v["avg_frame_rate"],
              "疑似黑场", len(ranges), "段", ranges[:10])
    if not audio:
        print("  无音轨")
    for s in audio:
        label = f"音频流 {s['index']}"
        lines = run(*base, "-map", f"0:{s['index']}", "-af",
                    "silencedetect=n=-45dB:d=0.5,volumedetect", "-f", "null", "-").stderr
        peaks = re.findall(r"max_volume: (\S+) dB", lines)
        rms = re.findall(r"mean_volume: (\S+) dB", lines)
        if not peaks or not rms:
            raise ValueError(label + " 没有可测量的样本")
        silences = re.findall(r"silence_start: (\S+)", lines)
        ends = re.findall(r"silence_end: (\S+)", lines)
        spans = [(a, ends[i] if i < len(ends) else "片尾") for i,a in enumerate(silences)]
        print(" ", label, "峰值", peaks[-1], "dBFS，均方根", rms[-1],
              "dBFS，疑似静音", len(spans), "段", spans[:10])
        if float(peaks[-1]) >= -0.1:
            print("  峰值接近满幅，复核原音和混音总线")


GROUPS = {
    "视频": "mp4 mov m4v mkv webm mpg mpeg avi mxf mts m2ts ts flv 3gp",
    "图片": "jpg jpeg png bmp heic heif avif tif tiff webp gif psd",
    "音频": "mp3 m4a aiff aif wav flac ogg opus aac wma caf",
    "字幕": "srt ass lrc vtt ssa",
    "文稿": "txt md doc docx pages rtf pdf odt fdx fountain",
    "表格": "xls xlsx csv tsv numbers ods",
}
TYPES = {"."+s: label for label, suffixes in GROUPS.items() for s in suffixes.split()}
COLUMNS = ["路径", "类别", "状态", "同内容首份", "容器秒数", "视频流秒数", "编码尺寸",
           "旋转角", "平均帧率", "音轨数", "场次镜号", "角色道具与场景", "动作视线与运镜",
           "入点状态", "出点状态", "声音信息", "可用源区间", "异常与证据"]


def inventory(inputs, output):
    files = {}
    for raw in inputs:
        if raw.is_symlink():
            raise ValueError(f"请指定实际文件或目录，跳过链接 {raw}")
        path = raw.resolve(strict=True)
        if path.is_dir():
            for f in sorted(path.rglob("*")):
                if f.is_file() and not f.is_symlink() and not any(
                        p.startswith(".") for p in f.relative_to(path).parts):
                    if f.suffix.lower() in TYPES:
                        files[f] = f.stat().st_size
        elif path.is_file():
            files[path] = path.stat().st_size
        else:
            raise ValueError(f"无法读取 {raw}")
    if not files:
        raise ValueError("未发现可分析的文件")
    from collections import Counter
    sizes = Counter(files.values())
    hashes = {}
    duplicates = failed = 0
    with output.open("x", encoding="utf-8-sig", newline="") as stream:
        table = csv.DictWriter(stream, COLUMNS, delimiter="\t", lineterminator="\n")
        table.writeheader()
        for file, size in files.items():
            kind = TYPES.get(file.suffix.lower(), "其他")
            row = {"路径": str(file), "类别": kind, "状态": "待读取内容"}
            try:
                if sizes[size] > 1:
                    digest = hashlib.sha256()
                    with file.open("rb") as handle:
                        while chunk := handle.read(1024 * 1024):
                            digest.update(chunk)
                    original = hashes.setdefault(digest.digest(), file)
                    if original != file:
                        row["同内容首份"] = str(original)
                        duplicates += 1
                if kind in ("视频", "音频", "图片"):
                    probe = json.loads(run("ffprobe", "-v", "error", "-show_format",
                                           "-show_streams", "-of", "json", str(file)).stdout)
                    streams = probe.get("streams", [])
                    v = next((s for s in streams if s.get("codec_type") == "video"
                              and not s.get("disposition", {}).get("attached_pic")), None)
                    row["音轨数"] = sum(s.get("codec_type") == "audio" for s in streams)
                    row["容器秒数"] = probe.get("format", {}).get("duration", "")
                    if kind in ("视频", "图片") and not v:
                        raise ValueError("未找到非封面视频流")
                    if kind == "音频" and not row["音轨数"]:
                        raise ValueError("未找到音频流")
                    if v:
                        row["编码尺寸"] = f"{v['width']}×{v['height']}"
                        row["旋转角"] = next((s["rotation"] for s in v.get("side_data_list", [])
                                              if "rotation" in s), v.get("tags", {}).get("rotate", 0))
                        if kind == "视频":
                            row["视频流秒数"] = v.get("duration", "")
                            row["平均帧率"] = v.get("avg_frame_rate", "")
                    row["状态"] = "已读参数，内容待核"
            except (OSError, ValueError, KeyError) as error:
                row["状态"] = "未完成 " + " ".join(str(error).split())[:200]
                failed += 1
            table.writerow(row)
    print(f"{len(files)} 件，逐字节相同的副本 {duplicates} 件，参数待查 {failed} 件。{output}")
    return bool(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="+")
    parser.add_argument("--inventory", type=Path, help="扫描文件或目录并写入新的素材表 TSV，不做长时解码")
    args = parser.parse_args()
    if args.inventory:
        try:
            sys.exit(int(inventory(args.inputs, args.inventory)))
        except (OSError, ValueError) as exc:
            sys.exit(f"素材表未完成，{exc}")
    failed = False
    for item in args.inputs:
        try:
            inspect(item)
        except (OSError, ValueError, KeyError) as error:
            failed = True
            print(item.name, "未完成检测", error, file=sys.stderr)
    sys.exit(int(failed))

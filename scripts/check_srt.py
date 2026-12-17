"""检查单层字幕，可比较两份 SRT 或生成逐句镜头核对表，原字幕保持不变。"""
import argparse
import csv
import json
import re
import sys
from fractions import Fraction
from pathlib import Path


def milliseconds(token):
    m = re.fullmatch(r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})", token)
    if not m:
        raise ValueError("无效时间码 " + token)
    h, minute, s, ms = map(int, m.groups())
    return ((h * 60 + minute) * 60 + s) * 1000 + ms


def read_cues(path):
    body = path.read_text(encoding="utf-8-sig").strip()
    if not body:
        raise ValueError("字幕为空")
    cues = []
    for n, block in enumerate(re.split(r"\n[ \t]*\n(?:[ \t]*\n)*", body), 1):
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].isdecimal() or lines[1].count("-->") != 1:
            raise ValueError(f"第 {n} 条缺少序号、时间或正文")
        start, end = [milliseconds(x.strip()) for x in lines[1].split("-->")]
        text = "\n".join(lines[2:]).strip()
        if not text or "-->" in text or "\x00" in text:
            raise ValueError(f"第 {n} 条为空或缺少分隔行")
        if start >= end or (cues and start < cues[-1][1]):
            raise ValueError(f"第 {n} 条时长非正、乱序或重叠，请核对字幕层")
        cues.append((start, end, text))
    return cues


def review_table(cues, output, sequence=None):
    """把真实句子位置与常速主线作时间交集，内容是否吻合由看图、听音确认。"""
    main_track = []
    cursor = Fraction(0)
    if sequence:
        data = json.loads(sequence.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or data.get("schema") != "jianying-boundaries-1" or not data.get("clips"):
            raise ValueError("请提供按剪辑顺序生成的边界索引 index.json")
        seen = set()
        for clip in data["clips"]:
            name = clip["id"]
            a, b, length = (Fraction(str(clip[k])) for k in ("in", "out", "duration"))
            if not isinstance(name, str) or not name.strip() or name in seen or not 0 <= a < b <= length:
                raise ValueError("请核对主线镜号和源入出点")
            seen.add(name)
            end = cursor + (b - a) * 1000
            main_track.append((name, round(cursor), round(end)))
            cursor = end
        print(f"按选段常速依次排列，画面合计 {float(cursor / 1000):.3f} 秒。需回剪映核实实际位置")
    records = []
    prev_end = 0
    first = 0
    for i, (a, b, text) in enumerate(cues, 1):
        overlaps = []
        covered = 0
        while first < len(main_track) and main_track[first][2] <= a:
            first += 1
        for j in range(first, len(main_track)):
            name, begin, end = main_track[j]
            if begin >= b:
                break
            start, stop = max(a, begin), min(b, end)
            if start < stop:
                overlaps.append(f"{name} {start/1000:.3f}–{stop/1000:.3f}")
                covered += stop - start
        gap = str(a - prev_end) if i > 1 else ""
        missing = b - a - covered if sequence else ""
        records.append([i, f"{a/1000:.3f}", f"{b/1000:.3f}", text.replace("\n",r"\n"),
                        gap, " / ".join(overlaps), missing, "", "", "", "", "", "待看图听音"])
        prev_end = b
    with output.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter="\t", lineterminator="\n")
        writer.writerow(["句序","成片入秒","成片出秒","字幕","距上条毫秒","常速相交镜头及成片秒数",
                         "主线未覆盖毫秒","说话人","关键词与动作","不可遮挡位置","候选补镜与源区间","切点及理由","复核"])
        writer.writerows(records)
    print(f"逐句核对表已保存到 {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("srt", type=Path)
    parser.add_argument("--duration", type=Fraction, help="项目时长，秒")
    parser.add_argument("--offset-ms", type=int, default=0, help="仅调整基准字幕的核对时间")
    parser.add_argument("--fps", type=Fraction, help="实际帧率，如 30 或 30000/1001")
    parser.add_argument("--compare", type=Path, help="另一份采用成片时间的现有字幕")
    parser.add_argument("--all", action="store_true", help="列出全部时间点供补录")
    parser.add_argument("--review-table", type=Path, help="写入新的逐句核对表 TSV")
    parser.add_argument("--sequence", type=Path, help="选填，按常速正放主线排序的取帧 index.json")
    opts = parser.parse_args()
    if opts.sequence and not opts.review_table:
        parser.error("--sequence 需要同时指定 --review-table")
    if opts.fps is not None and opts.fps <= 0:
        parser.error("帧率应为正数")
    tolerance = 1000 / opts.fps if opts.fps else 0
    cues = [(a+opts.offset_ms, b+opts.offset_ms, t) for a,b,t in read_cues(opts.srt)]
    if cues[0][0] < 0 or (opts.duration is not None and cues[-1][1] > opts.duration*1000+tolerance):
        raise ValueError("调整后超出项目范围，请核对片长及偏移")
    if opts.fps:
        for i,(a,b,t) in enumerate(cues,1):
            if round(a/tolerance) == round(b/tolerance):
                raise ValueError(f"第 {i} 条边界舍入后不足一帧")
    indices = {0, len(cues)-1, max(range(len(cues)), key=lambda i:len(cues[i][2]))}
    if len(cues)>1:
        indices.add(max(range(1,len(cues)), key=lambda i:cues[i][0]-cues[i-1][1]))
    print(f"{len(cues)} 条，需在剪映核对以下成片秒数")
    for i,(start,end,line) in enumerate(cues):
        if opts.all or i in indices:
            print(f"{i+1}\t{start/1000:.3f}\t{end/1000:.3f}\t"+line.replace("\n",r"\n"))
    if opts.compare:
        other = read_cues(opts.compare)
        if len(other) != len(cues):
            raise ValueError(f"条数不一致，实际 {len(other)}，预期 {len(cues)}")
        issues = []
        for i, ((a,b,t),(x,y,u)) in enumerate(zip(cues,other),1):
            if t != u:
                issues.append(f"第 {i} 条文字不同")
            if abs(x-a)>tolerance or abs(y-b)>tolerance:
                issues.append(f"第 {i} 条入/出偏差 {x-a:+d}/{y-b:+d} 毫秒")
        if issues:
            raise ValueError("\n".join(issues))
        print("两份字幕的文字、顺序和时间在指定容差内一致")
    if opts.review_table:
        review_table(cues, opts.review_table, opts.sequence)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, ZeroDivisionError) as err:
        sys.exit(f"请复核字幕，{err}")

#!/usr/bin/env python3
r"""将 UTF-8 TSV 中已对齐的字幕转换为 SRT。每行一条，字幕内用字面量 \n 换行。"""
import re
import sys
from pathlib import Path


def timestamp(value, line):
    value = value.strip().replace(".", ",")
    if not re.fullmatch(r"[0-9]{2}:[0-5][0-9]:[0-5][0-9],[0-9]{3}", value):
        raise ValueError(f"第 {line} 行时间码 {value!r} 无效，请用 HH:MM:SS.mmm 或 HH:MM:SS,mmm")
    return value  # 固定宽度，可直接比较时间顺序。


def convert(source):
    fields = ("start", "end", "subtitle")
    entries = []
    previous_end = "00:00:00,000"
    with source.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            try:
                row = raw.decode("utf-8-sig").rstrip("\r\n").split("\t")
            except UnicodeDecodeError:
                raise ValueError(f"第 {line} 行编码有误，请保存为 UTF-8") from None
            if line == 1:
                names = [s.strip() for s in row]
                if any(names.count(key) != 1 for key in fields):
                    raise ValueError("第 1 行须包含且仅各有一个 start、end、subtitle 列，用制表符分隔")
                indexes = [names.index(key) for key in fields]
                continue
            if not any(s.strip() for s in row):
                continue
            if len(row) != len(names):
                raise ValueError(f"第 {line} 行列数与第 1 行不同，请检查制表符")
            start, end, subtitle = (row[i] for i in indexes)
            if not subtitle.strip():
                continue
            lines = [part.strip() for part in subtitle.split(r"\n")]
            if not all(lines):
                raise ValueError(f"第 {line} 行字幕不能包含空白行")
            start, end = timestamp(start, line), timestamp(end, line)
            if end <= start:
                raise ValueError(f"第 {line} 行结束时间必须晚于开始时间")
            if start < previous_end:
                raise ValueError(f"第 {line} 行字幕与前一条重叠或顺序有误")
            previous_end = end
            text = "\n".join(lines)
            entries.append(f"{len(entries) + 1}\n{start} --> {end}\n{text}\n\n")
    if not entries:
        raise ValueError("从第 1 行起未找到可导出的字幕，请检查表头和字幕内容")
    return "".join(entries)


def main():
    if len(sys.argv) != 3:
        sys.exit("用法：python3 cues_to_srt.py 输入.tsv 输出.srt")
    source, output = map(Path, sys.argv[1:])
    try:
        content = convert(source)
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    except FileExistsError:
        sys.exit(f"输出文件已存在，请换一个文件名，未覆盖 {output}")
    except (ValueError, OSError) as error:
        sys.exit(f"字幕转换失败，{error}")
    print(f"字幕已保存至 {output}")


if __name__ == "__main__":
    main()

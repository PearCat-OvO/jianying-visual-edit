"""按源视频显示顺序提取实际首尾连续帧和裁切点。只输出检查用的图像和索引。"""
import argparse
import bisect
import csv
import json
import subprocess
import sys
import tempfile
from fractions import Fraction as F
from pathlib import Path

W, H = 320, 180
SIZE = W * H * 3


def run(args, data=None):
    p = subprocess.run(args, input=data if data is not None else b"", capture_output=True)
    if p.returncode:
        raise ValueError(p.stderr.decode(errors="replace")[-640:] or "媒体解码失败")
    return p.stdout


def frame_clock(path):
    # 以解码显示顺序与真实时间戳为准，兼容新版 duration 和旧版 pkt_duration。
    data = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "V:0",
        "-show_entries", "stream=width,height,avg_frame_rate,time_base,start_pts,duration_ts:"
        "frame=best_effort_timestamp,pts,pkt_duration,duration", "-of", "json", str(path)]))
    frames = data.get("frames", [])
    if not frames or not data.get("streams"):
        raise ValueError(f"{path.name} 未找到可解码画面")
    stream = data["streams"][0]
    step = F(stream["time_base"])
    values = [int(fr.get("best_effort_timestamp", fr.get("pts", -2**63))) for fr in frames]
    if min(values) == -2**63 or step <= 0 or any(a >= b for a,b in zip(values, values[1:])):
        raise ValueError(f"{path.name} 帧时间不完整或未递增，需回剪映逐帧复核")
    clock = [(v-values[0])*step for v in values]
    last = frames[-1]
    length = int(last.get("duration") or last.get("pkt_duration") or 0)
    if length <= 0 and stream.get("duration_ts"):
        length = int(stream.get("start_pts", values[0])) + int(stream["duration_ts"]) - values[-1]
    if length <= 0:
        raise ValueError(f"{path.name} 尾帧时长不明，无法可靠确定出点")
    clock.append(clock[-1]+length*step)
    return clock, stream, values[0]


def as_time(token, clock, default):
    if token is None or not token.strip():
        return default
    token = token.strip()
    if token.startswith("#"):
        number = int(token[1:])
        if not 0 <= number < len(clock):
            raise ValueError("源帧号越界 " + token)
        return clock[number]
    try:
        return F(token)
    except (ValueError, ZeroDivisionError) as error:
        raise ValueError(f"无法读取源时间 {token!r}，请填写秒数或 #帧号") from error


def select_range(clock, start, stop, window, span):
    a, b = as_time(start, clock, 0), as_time(stop, clock, clock[-1])
    if not 0 <= a < b <= clock[-1]:
        raise ValueError(f"区间 {start or '0'} 至 {stop or '末尾'} 越界或为空，视频流长 {float(clock[-1]):.9f} 秒")
    # 保留与 [入点，出点) 有显示交集的帧。出点恰好落在帧首时排除该帧。
    lo = bisect.bisect_right(clock,a)-1
    hi = bisect.bisect_left(clock,b)
    head = list(range(lo, bisect.bisect_left(clock, min(a+window,b))))
    tail = list(range(bisect.bisect_right(clock, max(a,b-window))-1,hi))
    first, last = list(range(min(span,len(clock)-1))), list(range(max(0,len(clock)-1-span),len(clock)-1))
    mid = bisect.bisect_right(clock, (a+b)/2)-1
    group = {"original_head":first, "original_tail":last,
             "head":head, "tail":tail, "middle":[mid]}
    return group, a, b


def extract(path, ids):
    # 通过帧序号选择，禁止自动补帧。先选再缩放，对旋转和非正方形像素做等比适配。
    groups = []
    for n in ids:
        if not groups or groups[-1][1]+1 < n:
            groups.append([n,n])
        else:
            groups[-1][1] = n
    terms = "+".join(f"between(n,{a},{b})" for a,b in groups)
    vf = (f"select='{terms}',scale=w='if(gt(dar,16/9),{W},max(1,round({H}*dar)))':"
          f"h='if(gt(dar,16/9),max(1,round({W}/dar)),{H})':flags=area,format=rgb24,"
          f"setsar=1,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=0x12171e")
    rgb = run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(path),"-map","0:V:0",
               "-vf",vf,"-fps_mode","passthrough","-frames:v",str(len(ids)),"-f","rawvideo","-pix_fmt","rgb24","-"])
    if len(rgb) != SIZE*len(ids):
        raise ValueError(f"{path.name} 解码帧数与索引不一致，停止使用这些时间码")
    return {n:rgb[i*SIZE:(i+1)*SIZE] for i,n in enumerate(ids)}


def jpeg(frames, output, columns=1, labels=None):
    rows = (len(frames)+columns-1)//columns
    filters = []
    if labels:
        filters.append(f"pad={W}:{H+27}:0:0:color=0x161d27")
        for i,label in enumerate(labels):
            # 标签仅接受内部生成的拉丁字符、数字和标点，不插入文件名或用户文本。
            filters.append(f"drawtext=fontfile=/System/Library/Fonts/Menlo.ttc:text='{label}':"
                           f"fontsize=15:fontcolor=white:x=8:y={H+5}:enable='eq(n,{i})'")
    filters.append(f"tile={columns}x{rows}:padding=3:color=0x0b1017")
    args = ["ffmpeg","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s",f"{W}x{H}",
            "-i","-","-vf",",".join(filters),"-frames:v","1","-c:v","mjpeg","-q:v","2",
            "-f","image2pipe","-"]
    try:
        encoded = run(args, b"".join(frames))
    except ValueError as err:
        if not labels or "drawtext" not in str(err).lower():
            raise
        print("当前 ffmpeg 无法标注帧号，按索引顺序读图", file=sys.stderr)
        return jpeg(frames, output, columns=columns)
    if not encoded.startswith(b"\xff\xd8"):
        raise ValueError("检查图编码失败")
    with output.open("xb") as handle:
        handle.write(encoded)


def spread(ids, n=4):
    return [ids[round(i*(len(ids)-1)/(n-1))] for i in range(n)]


def tiles(sheet, frames, ids, clock, label):
    for n in ids:
        sheet.append((frames[n], f"{label}  F{n}  {float(clock[n]):.4f}s"))


def make_sheet(entries, output, cols=4):
    jpeg([e[0] for e in entries], output, cols, [e[1] for e in entries])


def plan_rows(args):
    if args.plan:
        if args.inputs or args.start is not None or args.stop is not None:
            raise ValueError("使用 --plan 时请只在表内填写源文件和入出点")
        with args.plan.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file, delimiter="\t")
            if not reader.fieldnames or not {"id","source","in","out"} <= set(reader.fieldnames):
                raise ValueError("镜头表须含 id、source、in、out 列")
            if len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise ValueError("镜头表存在重复列名")
            for row in reader:
                if None in row or any(v is None for v in row.values()):
                    raise ValueError(f"镜头表第 {reader.line_num} 行列数不符")
                if not row["source"].strip():
                    raise ValueError(f"镜头表第 {reader.line_num} 行缺文件名")
                yield (row["id"].strip(),args.plan.parent / row["source"],row["in"],row["out"])
    else:
        if len(args.inputs)!=1 and (args.start is not None or args.stop is not None):
            raise ValueError("一次输入多个文件并指定入出点时，请使用 --plan")
        for i,source in enumerate(args.inputs,1):
            yield f"S{i:03}", source, args.start, args.stop


def process(rows, output, window, span):
    if not rows or len(set(r[0] for r in rows))!=len(rows) or not all(r[0] for r in rows):
        raise ValueError("需要有序镜头，镜头 id 应非空且不重复")
    if output.exists() or output.is_symlink():
        raise ValueError("检查目录已存在，请使用新目录名")
    if not 0 < window <= 5 or not 1 <= span <= 30:
        raise ValueError("连续窗口取 0 至 5 秒内的正数，原始首尾各取 1 至 30 帧")
    manifest = {"schema":"jianying-boundaries-1","clips":[]}
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        base = Path(tmp)
        sheets = base/"sheets"
        sheets.mkdir()
        for i,(name,path,start,stop) in enumerate(rows,1):
            src = path.resolve(strict=True)
            if not src.is_file():
                raise ValueError("不是本地媒体文件 " + str(src))
            clock,stream,origin = frame_clock(src)
            group,a,b = select_range(clock,start,stop,window,span)
            ids = sorted(set(n for series in group.values() for n in series))
            if len(ids)>1000:
                raise ValueError("单镜头选帧超过 1000，请调小 --window")
            frames = extract(src,ids)
            folder = base / f"{i:03}"
            folder.mkdir()
            # 单个滤镜批量输出所有帧，再核对张数。图像不包含字幕，便于看细节。
            pattern = folder / "img-%05d.jpg"
            run(["ffmpeg","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s",f"{W}x{H}",
                 "-i","-","-q:v","2","-start_number","0","-f","image2",str(pattern)],b"".join(frames.values()))
            entries = []
            for j,n in enumerate(ids):
                picture = folder/f"img-{j:05}.jpg"
                if not picture.is_file() or not picture.stat().st_size:
                    raise ValueError("缺少预期帧 " + str(n))
                entries.append({"frame":n,"pts":origin+int(clock[n]/F(stream["time_base"])),
                                "seconds":float(clock[n]),"until":float(clock[n+1]),
                                "image":picture.relative_to(base).as_posix()})
            summary = []
            tiles(summary, frames,[0,group["head"][0],group["middle"][0],group["tail"][-1]],clock,"REF")
            tiles(summary, frames,spread(group["head"]),clock,"IN")
            tiles(summary, frames,spread(group["tail"]),clock,"OUT")
            if group["tail"][-1] != len(clock)-2 or group["head"][0]!=0:
                tiles(summary, frames,spread(group["original_head"],2)+spread(group["original_tail"],2),clock,"RAW")
            make_sheet(summary,sheets/f"{i:03}.jpg")
            item = {"id":name,"source":str(src),"count":len(clock)-1,
                    "duration":float(clock[-1]),"in":float(a),"out":float(b),
                    "time_base":stream["time_base"],"first_pts":origin,
                    "fps":stream.get("avg_frame_rate"),"groups":group,"images":entries}
            manifest["clips"].append(item)
            print(f"{name}  {src.name}  F{group['head'][0]}–F{group['tail'][-1]}  共提取 {len(ids)} 帧")
        (base/"index.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        output.mkdir()
        for item in base.iterdir():
            item.rename(output/item.name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("inputs",nargs="*",type=Path,help="按实际镜头顺序列出文件")
    p.add_argument("-o","--output",required=True,type=Path,help="新目录")
    p.add_argument("--plan",type=Path,help="按顺序的镜头表 TSV")
    p.add_argument("--start",help="源入点秒数或 #帧号，首帧为 0")
    p.add_argument("--stop",help="不含本帧的源出点秒数或 #帧号")
    p.add_argument("--window",type=F,default=F(3,4),help="入出点向片内取连续帧的秒数")
    p.add_argument("--span",type=int,default=4,help="原始首尾附加帧数")
    args=p.parse_args()
    process(list(plan_rows(args)),args.output,args.window,args.span)


if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,KeyError,TypeError,ZeroDivisionError,csv.Error) as exc:
        sys.exit(f"边界检查失败，{exc}")

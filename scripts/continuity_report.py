"""围绕实际出入帧生成接缝对照图和复核表。只使用 boundary_frames.py 的本地索引。"""
import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from boundary_frames import run, spread, make_sheet, SIZE, W, H

CHECKS = {"hand": "角色用手", "prop": "道具状态", "direction": "运动方向",
          "costume": "衣饰", "axis": "轴线", "look": "视线", "place": "时空"}
RELATIONS = ("连续","反打","转场","闪回","平行","图形匹配","待判")


def context_table(path, pairs):
    if not path:
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        names = reader.fieldnames or []
        valid = {"left","right","relation","note"} | {k+s for k in CHECKS for s in ("_out","_in")}
        if not {"left","right","relation"} <= set(names) or set(names)-valid or len(names)!=len(set(names)):
            raise ValueError("复核表列名错误，需要 left、right、relation 及文档列名")
        for key in CHECKS:
            if (key+"_in" in names) != (key+"_out" in names):
                raise ValueError(f"{key}_out 与 {key}_in 需成对提供，无法确认的一侧可留空")
        result = {}
        for r in reader:
            if None in r or None in r.values():
                raise ValueError(f"第 {reader.line_num} 行列数错误")
            r = {k:v.strip() for k,v in r.items()}
            pair = (r["left"], r["right"])
            if pair in result or pair not in pairs or r["relation"] not in RELATIONS:
                raise ValueError(f"第 {reader.line_num} 行镜号重复、顺序不符或关系未知")
            result[pair] = r
        return result


def evidence(base, clip, side):
    entries = {e["frame"]:e for e in clip["images"]}
    ids = clip["groups"][side]
    if not ids or ids!=list(range(ids[0],ids[-1]+1)):
        raise ValueError("连续帧索引缺失")
    data, hashes = [], []
    for i in ids:
        item = entries[i]
        p = (base/item["image"]).resolve(strict=True)
        if base not in p.parents or p.suffix.lower()!=".jpg" or not p.is_file():
            raise ValueError("帧路径不在当前检查目录")
        raw = p.read_bytes()
        if not raw.startswith(b"\xff\xd8"):
            raise ValueError("缺少有效检查图")
        data.append(raw)
        hashes.append(hashlib.sha256(raw).digest())
    selected = spread(list(range(len(ids))))
    rgb = run(["ffmpeg","-v","error","-xerror","-f","image2pipe","-c:v","mjpeg","-i","-",
               "-fps_mode","passthrough","-pix_fmt","rgb24","-f","rawvideo","-"],
              b"".join(data[k] for k in selected))
    if len(rgb)!=4*SIZE:
        raise ValueError("接缝对照图解码异常")
    row = []
    for k,pos in enumerate(selected):
        i = ids[pos]
        label = "A OUT" if side=="tail" else "B IN"
        row.append((rgb[k*SIZE:(k+1)*SIZE], f"{label}  F{i}  {entries[i]['seconds']:.4f}s"))
    return row,hashes,entries[ids[-1 if side=="tail" else 0]]


def review(a, b, note):
    candidates = [k for k in range(1,min(len(a),len(b))+1) if a[-k:]==b[:k]]
    n = max(candidates,default=0)
    warnings = []
    if n:
        changing = len(set(b[:n]))>1
        warnings.append(f"缩略图连续相同 {n} 帧" + ("，复看动作重放" if changing else "，核实静止或停格"))
    relation = note.get("relation","待判")
    conflicts = []
    if relation=="连续":
        for k,label in CHECKS.items():
            x, y = note.get(k+"_out",""), note.get(k+"_in","")
            if x and y and x not in ("?","未知","待核") and y not in ("?","未知","待核") and x!=y:
                conflicts.append(f"{label} {x}→{y}")
        if conflicts:
            warnings.append("同一动作标注有差异，核查 " + "、".join(conflicts))
    elif relation in ("闪回","平行","转场","图形匹配"):
        warnings.append("检查时空提示和衔接意图")
    elif relation=="反打":
        warnings.append("核对视线落点、轴线及对白")
    if not warnings:
        warnings.append("需看实际动作、空间关系与听音")
    return n, "；".join(warnings)


def process(directory, output, context=None):
    base = directory.resolve(strict=True)
    info = json.loads((base/"index.json").read_text(encoding="utf-8"))
    if info.get("schema")!="jianying-boundaries-1" or len(info["clips"])<2:
        raise ValueError("需要同一份索引内至少两个有序镜头")
    clips = info["clips"]
    pairs = [(a["id"], b["id"]) for a,b in zip(clips,clips[1:])]
    notes = context_table(context,pairs)
    if output.exists() or output.is_symlink():
        raise ValueError("请使用不存在的输出目录")
    records = []
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(dir=output.parent) as temp:
        dest = Path(temp)
        for i, (a,b) in enumerate(zip(clips,clips[1:]),1):
            before, ah, fa = evidence(base,a,"tail")
            after, bh, fb = evidence(base,b,"head")
            j = notes.get((a["id"], b["id"]),{})
            overlap, suggestion = review(ah,bh,j)
            name = f"join-{i:03}.jpg"
            make_sheet(before+after,dest/name)
            # 两个边界图像间的差值只便于快速找出强烈视觉变化，不解释剧情。
            delta = sum(abs(x-y) for x,y in zip(before[-1][0],after[0][0]))/(255*SIZE)
            records.append([a["id"],b["id"],j.get("relation","待判"),fa["frame"],fb["frame"],
                f"{fa['seconds']:.6f}",f"{fb['seconds']:.6f}",f"{delta:.1%}",overlap,suggestion,
                j.get("note",""),name,"待看图","","","待剪映复核"])
        with (dest/"joins.tsv").open("x",encoding="utf-8-sig",newline="") as f:
            w = csv.writer(f,delimiter="\t",lineterminator="\n")
            w.writerow(["前镜","后镜","接缝类型","实出末帧","实入首帧","末帧起始秒","首帧起始秒",
                        "像素差","相同帧数","待查线索","备注","对照图","视觉结论","证据与修正","成片切点","回看"])
            w.writerows(records)
        output.mkdir()
        for f in dest.iterdir():
            f.rename(output/f.name)
    print(f"生成 {len(records)} 张接缝图，{sum(bool(r[8]) for r in records)} 处存在相同边界图。待逐项复核 {output/'joins.tsv'}")


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory",type=Path,help="取帧产生的目录")
    p.add_argument("-o","--output",type=Path,required=True,help="新建目录")
    p.add_argument("--context",type=Path,help="可选，按镜号记录目视判断的状态 TSV")
    args = p.parse_args()
    try:
        process(args.directory,args.output,args.context)
    except (OSError,ValueError,KeyError,IndexError,TypeError,csv.Error) as exc:
        sys.exit(f"接缝检查失败，{exc}")

"""按字幕列出音乐避让区间，可按已验证的节拍和画面动作给出候选切点。"""
import argparse
import sys
from fractions import Fraction as F
from pathlib import Path

sys.dont_write_bytecode = True
from check_srt import read_cues


def transients(audio, offset, seconds):
    """以局部能量上升定位候选起音。避免把长音本身当作持续重拍。"""
    import array
    import math
    import statistics
    import subprocess
    source = audio.resolve(strict=True)
    if not source.is_file():
        raise ValueError("需要本地音频")
    cmd = ["ffmpeg","-v","error","-nostdin","-xerror","-ss",str(float(offset)),
           "-i",str(source),"-t",str(float(seconds)),"-map","0:a:0","-ac","1",
           "-ar","12000","-f","s16le","-"]
    proc = subprocess.run(cmd,capture_output=True)
    if proc.returncode:
        raise ValueError(proc.stderr.decode(errors="replace")[-460:])
    samples=array.array("h",proc.stdout)
    if sys.byteorder!="little":
        samples.byteswap()
    if len(samples)<1200:
        raise ValueError("选定位置可用音频不足 0.1 秒")
    energy=[]
    for i in range(0,len(samples)-119,120):
        energy.append(math.sqrt(sum(x*x for x in samples[i:i+120])/120))
    floor=max(16,max(energy)*0.018)
    curve=[0.0]*len(energy)
    for i in range(2,len(energy)-1):
        prior=statistics.median(energy[max(0,i-8):i])
        curve[i]=max(0,energy[i]-prior)*max(0,energy[i]-min(energy[i-2:i]))
    minimum=max(floor**2,statistics.median(curve)*5,max(curve)*0.001)
    peaks=[]
    for i,value in enumerate(curve):
        if value<=minimum or value<max(curve[max(0,i-3):i+4]):
            continue
        if peaks and i-peaks[-1]<14:
            if value>curve[peaks[-1]]:
                peaks[-1]=i
        else:
            peaks.append(i)
    scale=max(curve) or 1
    return [(F(i,100),math.sqrt(curve[i]/scale)) for i in peaks], F(len(samples),12000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--srt", type=Path, help="采用成片时间的旁白字幕")
    parser.add_argument("--duration", type=F, required=True, help="时间线长度，秒")
    parser.add_argument("--gap", type=F, default=F("0.85"), help="合并短停顿的阈值，秒")
    parser.add_argument("--bpm", type=F)
    parser.add_argument("--anchor", type=F, help="成片中已知重拍的秒数")
    parser.add_argument("--stride", type=int, default=1, help="每隔几拍取一个点")
    parser.add_argument("--cuts", type=F, nargs="+", help="待比较的动作点，秒")
    parser.add_argument("--audio",type=Path,help="读取本地音乐，定位音量突起，供试听核实")
    parser.add_argument("--source-in",type=F,default=F(0),help="音乐源入点秒数")
    parser.add_argument("--at",type=F,default=F(0),help="音乐在成片的入点秒数，按正常速度计算")
    parser.add_argument("--markers",type=Path,help="将候选起音保存到新的 TSV")
    parser.add_argument("--tolerance-ms",type=int,default=100,help="切点与节拍相距过远时提醒保留原动作")
    args = parser.parse_args()
    if args.duration <= 0 or args.gap < 0 or args.stride < 1:
        parser.error("时长、拍数须为正，停顿阈值不可为负")
    if not args.srt and not args.cuts and not args.audio:
        parser.error("请提供 --srt、--audio 或 --cuts")
    if args.tolerance_ms<0 or not 0<=args.at<args.duration or args.source_in<0:
        parser.error("请核对音乐源入点、成片位置和允许偏差")
    if (args.markers or args.at or args.source_in) and not args.audio:
        parser.error("分析实际起音需要 --audio")
    if args.cuts and any(not 0<=t<args.duration for t in args.cuts):
        parser.error("动作点必须在片内")
    if args.cuts and (not args.bpm or args.bpm < 0 or args.anchor is None):
        parser.error("卡点需要正数 BPM 与实测重拍位置")
    if args.srt:
        checked_cues=read_cues(args.srt)
        if F(checked_cues[-1][1],1000)>args.duration:
            parser.error("旁白超过片长，请先核对时间基准")
    if args.audio:
        points,actual=transients(args.audio,args.source_in,args.duration-args.at)
        print(f"音乐覆盖成片 {float(args.at):.3f} 至 {float(args.at+actual):.3f} 秒")
        if args.duration-args.at-actual>F(1,100):
            print(f"音乐比所选范围短 {float(args.duration-args.at-actual):.3f} 秒，请核对片尾留白")
        print(f"候选起音 {len(points)} 处，按相对强度取前 12 个成片时间。需听检并核对乐句")
        print("  ".join(f"{float(t+args.at):.3f}" for t,v in sorted(sorted(points,key=lambda p:-p[1])[:12])))
        if args.markers:
            with args.markers.open('x',encoding='utf-8-sig',newline='') as f:
                f.write("音乐源秒数\t成片秒数\t相对强度\t听检结果\n")
                for t,v in points:
                    f.write(f"{float(t+args.source_in):.3f}\t{float(t+args.at):.3f}\t{v:.3f}\t待核\n")
    if args.srt:
        spans = []
        for a,b,_ in checked_cues:
            start, end = F(a,1000), F(b,1000)
            if spans and start - spans[-1][1] <= args.gap:
                spans[-1][1] = end
            else:
                spans.append([start,end])
        print("建议逐段核听的音乐关键帧，单位秒。开始降低 / 压低 / 保持至 / 恢复")
        for start,end in spans:
            fade = min(args.gap/3,F("0.20"))
            release = min(args.gap/2,F("0.35"))
            points = [max(0,start-fade),start,end,min(args.duration,end+release)]
            print("  ".join(f"{float(t):.3f}" for t in points))
    if args.cuts:
        step = F(60)*args.stride/args.bpm
        for cut in args.cuts:
            k = (cut-args.anchor)//step
            candidates = [args.anchor+i*step for i in (k,k+1)]
            beat = min((p for p in candidates if 0<=p<args.duration),
                       key=lambda p: abs(cut-p), default=None)
            if beat is None:
                print(f"{float(cut):.3f} 附近无片内节拍")
            else:
                diff=(beat-cut)*1000
                hint="优先保留动作，考虑移动音乐" if abs(diff)>args.tolerance_ms else "复核口型和动作"
                print(f"动作 {float(cut):.3f}  候选拍点 {float(beat):.3f}  差 {float(diff):+.0f} ms  {hint}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as err:
        sys.exit(f"无法核对音乐位置，{err}")

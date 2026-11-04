# -*- coding: utf-8 -*-
"""下载公开音频或播放页中的音源，可选裁剪和分离人声，写入语音库。"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error

try:
    from scripts.rvc.audio_source import audio_urls, open_audio, sniff_kind
except ModuleNotFoundError:
    from audio_source import audio_urls, open_audio, sniff_kind

MAX_BYTES = 80 * 1024 * 1024


#: 流式下载的块大小（64KB）：够大不至于磨蹭，够小能「按块落盘、按块判进度」。
CHUNK_BYTES = 64 * 1024
#: 连续这么多秒**一个字节都没收到** → 判定下载停滞（不再傻等墙钟）。
DEFAULT_STALL_S = 30.0
#: 一次下载的总时长上限（秒）：停滞管「一条都不来」，它管「一直来但太慢」。
DEFAULT_DOWNLOAD_TIMEOUT_S = 300.0
#: 每这么久打印一行下载进度（父进程翻阶段、人看速度都靠它）。
PROGRESS_EVERY_S = 2.0


def _mb(n):
    return n / 1048576.0


def _sniff_kind(path):
    try:
        with open(path, 'rb') as f:
            return sniff_kind(f.read(4096))
    except OSError:
        return 'unknown'


def _audio_url_in_html(path, base=''):
    try:
        with open(path, 'rb') as f:
            urls = audio_urls(f.read(512 * 1024).decode('utf-8', 'replace'), base)
        return urls[0] if urls else ''
    except OSError:
        return ''


def download(url, dest, stall_seconds=DEFAULT_STALL_S,
             timeout=DEFAULT_DOWNLOAD_TIMEOUT_S,
             progress_every=PROGRESS_EVERY_S):
    """流式下载已核验的音频，失败时清理半成品。"""
    dest = str(dest)
    part = dest + '.part'
    stall_seconds = max(1.0, float(stall_seconds or DEFAULT_STALL_S))
    timeout = max(1.0, float(timeout or DEFAULT_DOWNLOAD_TIMEOUT_S))
    # socket 超时取两者的较小值：一次 read() 阻塞这么久还没回字节，就一定是
    # 「停滞」或「超时」之一 —— 这两条必须由**我们自己**认账，不能像老实现
    # 那样把判定权全交给 urlopen(timeout=)。
    sock_timeout = max(1.0, min(stall_seconds, timeout))
    got, total = 0, 0
    started = last_byte = last_print = time.monotonic()
    printed = False

    def _size_txt():
        return ('共 %.1f MB' % _mb(total)) if total else '大小未知'

    try:
        source = open_audio(url, deadline=started + timeout, timeout=sock_timeout)
        with source.response as r:
            try:
                total = int(r.headers.get('Content-Length') or 0)
            except (TypeError, ValueError):
                total = 0
            print('下载开始：%s（%s）'
                  % (url, ('%.1f MB' % _mb(total)) if total else '大小未知'),
                  flush=True)
            # 用 read1 不用 read：read(n) 会**一直等到凑满 n 字节**才返回，
            # 服务器每 100ms 吐 16 个字节时它永不返回 → 总时长上限根本轮不到判
            # （实测拖到 43 秒才认账）。read1 收到一点就回，循环才能每一小块都
            # 检查一次「停滞 / 超时」。
            read_chunk = getattr(r, 'read1', None) or r.read
            with open(part, 'wb') as f:
                pending = source.head
                while True:
                    try:
                        chunk = pending or read_chunk(CHUNK_BYTES)
                        pending = b''
                    except (socket.timeout, TimeoutError):
                        now = time.monotonic()
                        if now - started >= timeout:
                            raise RuntimeError(
                                '下载超时：超过 %d 秒还没下完（已下 %.1f MB，%s）'
                                % (int(timeout), _mb(got), _size_txt()))
                        raise RuntimeError(
                            '下载停滞：%d 秒没有收到数据（已下 %.1f MB），'
                            '可能服务器限速/链接失效'
                            % (max(1, int(round(now - last_byte))), _mb(got)))
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    now = time.monotonic()
                    last_byte = now
                    if got > MAX_BYTES:
                        raise RuntimeError(
                            '下载内容超过 %d MB 上限（已下 %.1f MB）：这不是一首歌，'
                            '换条链接' % (MAX_BYTES // 1048576, _mb(got)))
                    if now - started >= timeout:
                        raise RuntimeError(
                            '下载超时：超过 %d 秒还没下完（已下 %.1f MB，%s）'
                            % (int(timeout), _mb(got), _size_txt()))
                    # 第一块必打一行（快链接也得让父进程看见「下载中 已 X MB」），
                    # 之后每 progress_every 秒一行。
                    if (not printed) or (now - last_print >= progress_every):
                        printed = True
                        last_print = now
                        speed = got / max(0.001, now - started) / 1024.0
                        print('下载中 已 %.1f MB%s（%.0f KB/s）'
                              % (_mb(got),
                                 (' / 共 %.1f MB' % _mb(total)) if total else '',
                                 speed), flush=True)
        if not got:
            raise RuntimeError('下载内容为空：服务器一个字节也没给（链接失效或被拦）')
        size = os.path.getsize(part)
        if total and size < total:
            raise RuntimeError('下载不完整：收到 %d / %d 字节' % (size, total))
        if _sniff_kind(part) != 'audio':
            raise RuntimeError('下载到的不是音频')
        os.replace(part, dest)      # 下完才改名：中途死掉只会留下 .part
        return got
    except BaseException:
        # 任何失败都不许留半成品（父进程靠「语音库里有没有文件」判活，
        # 半截文件会让它以为下完了）。
        try:
            os.unlink(part)
        except OSError:
            pass
        raise


def _kill_tree(proc):
    """杀掉一个子进程**和它派生的孙进程**（收尾失败不抛）。

    为什么不能只用 subprocess.run(timeout=…)：它超时只 kill **直接子进程**，
    ffmpeg / pymss 自己再拉起的子进程会活下来继续占内存
    （本机出过「一个卡死的合成吃了 4.2 GB 内存」）。
    """
    if proc is None:
        return
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                           capture_output=True, timeout=60)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception as e:  # noqa: BLE001
        print('杀进程树失败：%s' % e, flush=True)
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def run(cmd, timeout=1800, cwd=None, env=None):
    """跑一个子进程并收回它的输出；**超时杀整棵进程树**。

    输出用 PIPE 但**边跑边读**（communicate），所以不会像「只在结束后读」
    那样把管道写满、把子进程自己堵死。
    """
    kwargs = {'cwd': cwd or None, 'env': env}
    if os.name == 'nt':
        # 自己开一个进程组 —— taskkill /T 才杀得到这一整棵
        kwargs['creationflags'] = getattr(
            subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    else:
        kwargs['start_new_session'] = True
    p = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True,
                         encoding='utf-8', errors='replace', **kwargs)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        try:
            out, _ = p.communicate(timeout=15)
        except Exception:  # noqa: BLE001
            out = ''
        raise RuntimeError('命令超过 %d 秒还没结束（已杀掉整棵进程树）: %s'
                           % (int(timeout),
                              ' '.join(str(c) for c in cmd[:6])))
    if p.returncode != 0:
        tail = (out or '')[-600:]
        raise RuntimeError('命令失败: %s\n%s'
                           % (' '.join(str(c) for c in cmd[:6]), tail))
    return out or ''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', required=True)
    ap.add_argument('--lib-dir', required=True, help='语音库目录（绝对路径）')
    ap.add_argument('--start', type=float, default=0.0, help='起始秒')
    ap.add_argument('--end', type=float, default=0.0, help='结束秒（0 = 到结尾）')
    ap.add_argument('--separate', action='store_true', help='分离人声（去伴奏）')
    ap.add_argument('--model', default='bs_roformer_anvuew_sdr_12.45.ckpt')
    ap.add_argument('--name', default='', help='输出文件名（不含扩展名）')
    # —— 本机环境：由调用方从 config 注入，或读环境变量；脚本里不写死 ——
    ap.add_argument('--rvc-root', default=os.environ.get('RVC_ROOT', ''),
                    help='RVC 安装目录（默认读环境变量 RVC_ROOT）')
    ap.add_argument('--ffmpeg', default=os.environ.get('RVC_FFMPEG', ''),
                    help='ffmpeg 可执行文件（默认读 RVC_FFMPEG，其次 PATH 上的）')
    ap.add_argument('--device', default=os.environ.get('RVC_DEVICE', 'cpu'),
                    help='人声分离用的 torch 设备（cpu / cuda）。'
                         '**默认 cpu** —— CPU 模式下绝不去碰 CUDA')
    ap.add_argument('--stall-seconds', type=float,
                    default=float(os.environ.get('RVC_DOWNLOAD_STALL_S', '')
                                  or DEFAULT_STALL_S),
                    help='连续这么多秒收不到数据就判下载停滞（默认 %(default)s）')
    ap.add_argument('--download-timeout', type=float,
                    default=float(os.environ.get('RVC_DOWNLOAD_TIMEOUT_S', '')
                                  or DEFAULT_DOWNLOAD_TIMEOUT_S),
                    help='单次下载的总时长上限，秒（默认 %(default)s）')
    ap.add_argument('--work-dir', default=os.environ.get('RVC_FETCH_WORK', ''),
                    help='中间文件目录（默认 <rvc-root>/logs/fetch，'
                         '没有 rvc-root 就用系统临时目录）')
    args = ap.parse_args()

    rvc_root = os.path.abspath(args.rvc_root) if args.rvc_root else ''
    if rvc_root and not os.path.isdir(rvc_root):
        raise RuntimeError('RVC 根目录不存在：%s' % rvc_root)
    ffmpeg = args.ffmpeg or shutil.which('ffmpeg') or 'ffmpeg'
    env = dict(os.environ)
    # **必须把父进程的 PYTHONPATH 丢掉，只留 RVC 根**：
    # 桌宠主进程的 PYTHONPATH 里带着项目的 .local-packages，那里面有一份 numpy；
    # 一旦被继承，RVC venv 里的 torch 会去 import 那份 numpy 并直接炸：
    #   ImportError: Error importing numpy ... No module named 'numpy._core._multiarray_umath'
    # （实测：同一条分离命令，带上 .local-packages 必失败，不带就正常。）
    # pymss 只需要能从 RVC 根 import 到 tools.*，venv 自己的 site-packages 不受影响。
    env.pop('PYTHONHOME', None)
    env['PYTHONPATH'] = rvc_root or ''
    cwd = rvc_root or None
    work = args.work_dir or (os.path.join(rvc_root, 'logs', 'fetch') if rvc_root
                             else os.path.join(tempfile.gettempdir(),
                                               'pet_rvc_fetch'))
    os.makedirs(work, exist_ok=True)
    incoming = os.path.join(args.lib_dir, 'incoming')
    os.makedirs(incoming, exist_ok=True)

    stem = args.name or ('song_' + os.urandom(4).hex())
    # 后缀用 .bin（不是 .raw）：ffmpeg probe 失败时会按后缀猜格式，
    # .raw 会被当成 rawvideo 硬解 → 报「Invalid pixel format」，把真正的原因埋掉。
    raw = os.path.join(work, stem + '.bin')
    n = download(args.url, raw, stall_seconds=args.stall_seconds,
                 timeout=args.download_timeout)
    # flush=True：调用方是**边跑边读**输出的（靠这些行判断卡在哪一步），
    # 缓冲住就白读了。
    print('已下载 %.1f MB -> %s' % (n / 1048576, raw), flush=True)

    # 统一转成 44.1k 单声道 wav（RVC 内部会再重采样，格式统一更省事）
    wav = os.path.join(work, stem + '.wav')
    cmd = [ffmpeg, '-y', '-v', 'error']
    if args.start > 0:
        cmd += ['-ss', str(args.start)]
    if args.end > 0:
        cmd += ['-t', str(args.end - args.start)]
    cmd += ['-i', raw, '-ac', '1', '-ar', '44100', wav]
    run(cmd, timeout=300)
    print('已转码 ->', wav, flush=True)

    final = wav
    cands = []
    if args.separate:
        outdir = os.path.join(work, stem + '_sep')
        os.makedirs(outdir, exist_ok=True)
        run([sys.executable, '-m', 'tools.pymss.cli', 'infer', args.model,
             '--input', wav, '--output', outdir, '--device', args.device,
             '--format', 'wav'], timeout=3600, cwd=cwd, env=env)
        # 优先取人声轨（vocals）；没有就退回分离目录里最大的那个 wav
        for root, _, files in os.walk(outdir):
            for fn in files:
                if fn.lower().endswith('.wav'):
                    fp = os.path.join(root, fn)
                    cands.append((os.path.getsize(fp), fp))
        if not cands:
            raise RuntimeError('人声分离没有产出任何 wav')
        cands.sort(reverse=True)
        pick = None
        for size, fp in cands:
            if 'vocal' in os.path.basename(fp).lower():
                pick = fp
                break
        pick = pick or cands[0][1]
        print('分离产物:', [c[1] for c in cands], '-> 选用', pick, flush=True)
        final = pick

    dest = os.path.join(incoming, stem + '.wav')
    if os.path.abspath(final) != os.path.abspath(dest):
        run([ffmpeg, '-y', '-v', 'error', '-i', final, '-ac', '1',
             '-ar', '44100', dest], timeout=300)
    rel = os.path.join('incoming', stem + '.wav').replace('\\', '/')
    out = {'ok': True, 'name': rel, 'bytes': os.path.getsize(dest)}

    # 伴奏轨也留着：翻唱时可以把「她的嗓子 + 原曲伴奏」混回去，就是完整翻唱；
    # 只用人声轨就是清唱。两个都给，让调用方（AI）自己选。
    if args.separate:
        inst = None
        for size, fp in cands:
            # pymss 输出的伴奏轨叫 <name>_instrument.wav（是 instrument 不是
            # instrumental，早先按 'instrumental' 匹配找不到它，
            # 伴奏就永远没被复制出去）。
            if 'instrument' in os.path.basename(fp).lower():
                inst = fp
                break
        if inst:
            inst_dest = os.path.join(incoming, stem + '.instrumental.wav')
            run([ffmpeg, '-y', '-v', 'error', '-i', inst, '-ac', '1',
                 '-ar', '44100', inst_dest], timeout=300)
            out['instrumental'] = os.path.join(
                'incoming', stem + '.instrumental.wav').replace('\\', '/')
            out['instrumentalBytes'] = os.path.getsize(inst_dest)
            print('伴奏轨 ->', out['instrumental'], flush=True)

    print(json.dumps(out, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except urllib.error.HTTPError as e:
        print(json.dumps({'ok': False, 'error': f'HTTP {e.code}'}, ensure_ascii=False))
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({'ok': False, 'error': str(e)[:400]}, ensure_ascii=False))
        sys.exit(1)

"""Offline, bounded video decoding; only a poster and an MP4 leave this child."""
import ctypes
import json
import math
import os
from pathlib import Path
import resource
import signal
import sys


def run(directory, parent):
    from .sandbox import restrict
    from .photo_exec import run_codec
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
        raise RuntimeError("Parent disappeared")
    root = Path(directory).resolve()
    restrict(str(root), sys.executable, 0, read_only=(str(Path(sys.prefix)), str(Path(__file__).parent)), network=False)
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (900, 900))
    resource.setrlimit(resource.RLIMIT_FSIZE, (128 * 1024**2, 128 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Closed demuxer/protocol lists prevent playlists and external references.
    source = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm,avi",
              "-threads", "2", "-i", str(root / 'original')]
    report = run_codec(["/usr/bin/ffprobe", "-v", "error", *source, "-select_streams", "v:0",
                             "-show_entries", "stream=width,height,codec_name:stream_tags=rotate:stream_side_data=rotation:format=duration",
                             "-of", "json"], root, 30)
    if len(report) > 16384:
        raise ValueError("Invalid video metadata")
    report = json.loads(report)
    stream = report['streams'][0]
    width, height = stream['width'], stream['height']
    duration = float(report.get('format', {}).get('duration', 0))
    if type(width) is not int or type(height) is not int or min(width, height) <= 0 or not math.isfinite(duration) or duration < 0:
        raise ValueError("Invalid video dimensions or duration")
    rotation = stream.get('tags', {}).get('rotate', 0)
    for side in stream.get('side_data_list', []):
        rotation = side.get('rotation', rotation)
    if round(float(rotation)) % 180 == 90:
        width, height = height, width
    common = ["/usr/bin/ffmpeg", "-v", "error", "-nostdin", "-filter_threads", "2", *source,
              "-map", "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]
    run_codec([*common, "-ss", str(min(1, duration / 10)), "-frames:v", "1",
                    "-vf", "scale=w='max(1,min(iw*sar,min(2048,2048*dar)))':h='max(1,ow/dar)',setsar=1",
                    "-threads", "2", str(root / 'preview-source.png')], root, 60)
    run_codec([*common, "-map", "0:a:0?", "-vf",
                    "scale=w='max(2,trunc(min(iw*sar,min(1920,1080*dar))/2)*2)':h='max(2,trunc(ow/dar/2)*2)',setsar=1",
                    "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "23",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                    str(root / 'playback.mp4')], root, 840)
    metadata = dict(width=width, height=height, format='video', duration_ms=round(duration * 1000),
                    video_codec=str(stream.get('codec_name', ''))[:64])
    (root / 'preview-source.json').write_text(json.dumps(metadata))


if __name__ == '__main__':
    run(*sys.argv[1:])

"""One credential-free, file-backed parser invocation; output is always bounded."""

import codecs
import json
import os
from pathlib import Path
import resource
import sys
import ctypes
import signal
import warnings
import subprocess
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parent))


class NoContent(ValueError):
    pass


def parts(stream, format):
    if format == "text":
        decoder = codecs.getincrementaldecoder("utf-8")()
        while block := stream.read(65536):
            yield dict(text=decoder.decode(block), location={}, method="text")
        yield dict(text=decoder.decode(b"", final=True), location={}, method="text")
    elif format == "pdf":
        yield from pdf_parts(stream, sys.argv[4], resume.get("page", 0), info)
    elif format == "image":
        yield from image_parts(stream, sys.argv[4])
    elif format == "wav":
        import wave
        with wave.open(stream, "rb") as audio:
            info.update(content_read=False, audio=dict(
                channels=audio.getnchannels(), sample_rate=audio.getframerate(),
                bits_per_sample=audio.getsampwidth()*8, frames=audio.getnframes(),
                duration_seconds=audio.getnframes()/audio.getframerate(),
                compression=audio.getcomptype(),
            ))
        yield dict(text="Observed WAV header (not transcribed; does not establish speech or topic): "
                   + json.dumps(info['audio']), location={}, method="metadata")
    else:
        for text in iter_text(stream, "." + format):
            location = (
                {"sheet": text.split("!", 1)[0]}
                if format in ("xlsx", "xlsm", "ods")
                else {"part": text.split(" · ", 1)[0]}
                if format in ("docx", "docm")
                else {"slide": int(text.split("\n", 1)[0].split()[1])}
                if format in ("pptx", "pptm", "odp")
                else {}
            )
            yield dict(text=text, location=location, method="office")
        yield from office_images(stream, sys.argv[4])


def portion(stream, format, offset):
    started = monotonic()
    skipped, used, output, blocks = resume.get("base", 0), 0, [], []
    for block in parts(stream, format):
        part = block["text"]
        block_base = offset + used if used else skipped
        if "\0" in part:
            raise ValueError("Control character")
        if skipped + len(part) <= offset:
            skipped += len(part)
            continue
        part = part[max(0, offset - skipped) :]
        skipped = offset
        available = 60000 - used
        output.append(part[:available])
        if part[:available]:
            end = offset + used + min(available, len(part))
            if (
                blocks
                and block["method"] == "office"
                and blocks[-1]["location"] == block["location"]
                and blocks[-1]["method"] == "office"
            ):
                blocks[-1]["end"] = end
            else:
                blocks.append(
                    dict(location=block["location"], method=block["method"], start=offset + used, end=end)
                )
        used += min(available, len(part))
        if len(part) > available:
            bookmark = (
                dict(page=block["location"]["page"] - 1, base=block_base)
                if "page" in block["location"]
                else None
            )
            return dict(text="".join(output), next_offset=offset + used, blocks=blocks, _resume=bookmark)
        if (
            format == "pdf"
            and used
            and monotonic() - started >= 15
            and block["location"]["page"] < info["pages"]
        ):
            return dict(
                text="".join(output),
                next_offset=offset + used,
                blocks=blocks,
                _resume=dict(page=block["location"]["page"], base=offset + used),
            )
    text = "".join(output)
    if format != "text" and offset == 0 and not text.strip():
        raise NoContent("Missing text")
    return dict(text=text, next_offset=None, blocks=blocks)


if __name__ == "__main__":
    try:
        if sys.argv[1] == "ocr":
            if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(sys.argv[3]):
                raise SystemExit(126)
            try:
                os.execve(
                    "/usr/bin/tesseract",
                    [
                        "/usr/bin/tesseract",
                        str(Path(sys.argv[2]) / "ocr.png"),
                        "stdout",
                        "-l",
                        "deu+eng",
                        "--psm",
                        "3",
                        *(["tsv"] if len(sys.argv)>4 and sys.argv[4]=="tsv" else []),
                    ],
                    {"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "2"},
                )
            except OSError:
                raise SystemExit(126)
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from document_reader import pdf_parts, image_parts, office_images, view
        from office_text import iter_text
        from sandbox import restrict
        from PIL import Image

        Image.init()
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        Image.MAX_IMAGE_PIXELS = 80_000_000
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(sys.argv[7]):
            raise RuntimeError("parent_binding_failed")
        restrict(
            sys.argv[4],
            sys.executable,
            0,
            network=False,
            read_only=[sys.prefix, str(Path(__file__).parent), "/etc/fonts"],
        )
        resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
        resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024**2, 32 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.chdir(sys.argv[4])
        resume = json.loads(sys.argv[6])
        info = {"text_extraction_performed": sys.argv[5] == "-" and sys.argv[2] != "wav"}
        with os.fdopen(int(sys.argv[1]), "rb", closefd=False) as stream:
            stream.seek(0)
            result = (
                view(stream, sys.argv[2], int(sys.argv[5]), sys.argv[4])
                if sys.argv[5] != "-"
                else portion(stream, sys.argv[2], int(sys.argv[3]))
            )
            result["coverage"] = info
            print(json.dumps(result, ensure_ascii=False))
    except NoContent:
        print(json.dumps(dict(error="no_content")))
    except PermissionError as error:
        print(
            json.dumps(
                dict(
                    error="password_required"
                    if error.args == ("password_required",)
                    else "isolation_unavailable"
                )
            )
        )
    except (MemoryError, OverflowError):
        print(json.dumps(dict(error="resource_limit")))
    except ImportError:
        print(json.dumps(dict(error="parser_unavailable")))
    except (subprocess.TimeoutExpired,):
        print(json.dumps(dict(error="resource_limit")))
    except Exception as error:
        import traceback

        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(
            json.dumps(
                dict(
                    error="parse_failed",
                    diagnostic=dict(type=type(error).__name__, function=frame.name, line=frame.lineno),
                )
            )
        )

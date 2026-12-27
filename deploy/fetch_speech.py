"""Fetch one hash-pinned source archive during the isolated image build, and change it in one respect.

whisper.cpp 1.9.4 takes a shorter window (`--audio-ctx`) only after it has named the language: with `-l auto` that
costs one encoding of the full 30 s, and the same start is then encoded again to be written down. Changed: the
language is named from the asked window, and that encoding is the one that is written down."""

import hashlib
import io
import tarfile
from urllib.request import urlopen
import json
from pathlib import Path

# Each text stands exactly once in src/whisper.cpp of the pinned source.
CHANGES = (
    (
        "    // auto-detect language if not specified\n",
        "    state->exp_n_audio_ctx = std::min(params.audio_ctx, whisper_n_audio_ctx(ctx));\n"
        "    bool encoded = false; // the start of the recording, by the language detection below\n"
        "    // auto-detect language if not specified\n",
    ),
    (
        "        state->lang_id = lang_id;\n        params.language = whisper_lang_str(lang_id);\n",
        "        state->lang_id = lang_id;\n        params.language = whisper_lang_str(lang_id);\n"
        "        encoded = true;\n",
    ),
    (
        "        if (!whisper_encode_internal(*ctx, *state, seek, params.n_threads, params.abort_callback, params.abort_callback_user_data)) {\n",
        "        const bool done = encoded && seek == 0;\n"
        "        encoded = false;\n"
        "        if (!done && !whisper_encode_internal(*ctx, *state, seek, params.n_threads, params.abort_callback, params.abort_callback_user_data)) {\n",
    ),
)


def patch(root):
    """Apply CHANGES to the unpacked source; another source than the pinned one stops the build."""
    path = root / "src/whisper.cpp"
    text = path.read_text()
    for before, after in CHANGES:
        if text.count(before) != 1:
            raise SystemExit("Speech source changed: the patch does not apply")
        text = text.replace(before, after)
    path.write_text(text)


def main():
    pin = json.loads(Path(__file__).with_name("media_models.json").read_text())["speech"]
    with urlopen(pin["source_url"], timeout=180) as response:
        data = response.read(16 * 1024**2)
    if hashlib.sha256(data).hexdigest() != pin["source_hash"]:
        raise SystemExit("Speech source checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(data)) as source:
        source.extractall("/build", filter="data")
    patch(Path(f"/build/whisper.cpp-{pin['version']}"))


if __name__ == "__main__":
    main()

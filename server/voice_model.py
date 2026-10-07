"""Pinned native CPU synthesis; public Apache-2.0 Qwen weights, no voice cloning."""

VERSION = "b11433"
SOURCE_URL = "https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/b11433"
SOURCE_HASH = "f498f2237c16f893838d6675a69ddacb36043490c2b37efb18b22394d8605665"
REVISION = "ca27d74bc954b73dadab5b71ca265d87fc861a7c"
BASE_URL = "https://huggingface.co/ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF/resolve/" + REVISION + "/"
MODELS = (
    (
        "Qwen3-TTS-12Hz-1.7B-Base-Q4_K_M.gguf",
        1035965280,
        "8d18c94acb2addd042f97da63c98be144eafa76d0d9495177eab65130cf85129",
    ),
    (
        "mmproj-Qwen3-TTS-12Hz-1.7B-Base-Q8_0.gguf",
        446422912,
        "6fd65188839bcd6ecc91b277ad471e22a0edfada4699a0fe82f1165c18cfcce2",
    ),
)
LANGUAGES = ("de", "en", "fr", "it", "es", "pt", "ru", "zh", "ja", "ko")

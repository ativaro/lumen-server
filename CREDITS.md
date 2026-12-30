# Open-source credits

Lumen Server stands on the work of many people and projects. Thank you to the authors of everything
named here, and to all the others whose work is part of our images.

This page names the most important ones in plain words. The complete inventory with versions and
license texts is in `THIRD_PARTY_NOTICES.md` and in the `licenses/` folder. The source code of the GPL,
LGPL and MPL programs that ship in our images is offered in `licenses/SOURCE-OFFER.txt`.

## Models

- **BiRefNet_lite** (Peng Zheng and co-authors, MIT, github.com/ZhengPeng7/BiRefNet) cuts the subject out of a
  photo.
- **SigLIP 2** (Google, Apache-2.0) suggests subjects for photo search. We use the
  B/16-224 model converted to ONNX by the ONNX Community.
- **Real-ESRGAN** (Xintao Wang and contributors, BSD-3-Clause) enlarges and restores photos.
- **dlib** (Davis E. King; code Boost Software License 1.0, face models released into the public domain,
  CC0) finds and compares faces, on your server only. The face models were trained on face images from
  public research sets and from the internet (see the dlib-models README, kept in `licenses/photos/`).
  We name this openly so that you can judge for yourself.
- **Multilingual MiniLM** (Sentence Transformers, Apache-2.0) powers the local meaning search.
- **Whisper** (OpenAI, MIT) and **whisper.cpp** with GGML (The ggml authors, MIT) turn speech into text;
  **WeSpeaker** (CC BY 4.0, trained on VoxCeleb2) tells voices apart; **Qwen3-TTS** (Qwen team,
  Apache-2.0), run with **llama.cpp** (MIT), reads text aloud. These three are optional and are
  downloaded only when an administrator asks for them.

## Programs

- **Debian** and **Alpine Linux**, **PostgreSQL**, **Caddy** (Apache-2.0), **Tesseract** (Apache-2.0),
  **ImageMagick**, **LibRaw** and **ONNX Runtime** (MIT) do the heavy lifting in our images.
- **LiveKit** (Apache-2.0) carries sound, picture and shared screens in meetings.
- **Docker** and **Compose** (Apache-2.0), **restic** (BSD-2-Clause) and, in a Kubernetes cluster, **kubectl**
  (Apache-2.0) do the work of the update service.
- **nom-exif** (MIT) reads camera information, capture dates and locations in photos and videos.
- **FFmpeg** with x264, x265 and Xvid (GPL) and **libheif** with **libde265** (LGPL) read and write
  photos and videos. Video formats such as H.264 and H.265 are covered by patents in some countries.
  The programs' licenses are met by our source offer; patent licenses are a separate matter that we do
  not grant. We ship these programs in the form Debian builds them.
- **OpenCode** (MIT) is our coding agent engine. The published images do not contain it: a running
  server downloads it from its makers, and their terms apply to it. Images up to release 2026.12.7 and
  images you build yourself contain it. It runs on the **Bun** runtime, which contains
  **JavaScriptCore** and **WebCore** (LGPL-2), **tinycc** (LGPL-2.1) and other libraries;
  `licenses/SOURCE-OFFER.txt` says how to get their source code and how to replace a library. Its
  built-in web page is written with **Rune** and **PsychoScript** (MIT) and uses
  the **Inter**, **CommitMono**, **OpenMono** and **IBM Plex Mono** fonts, **Nerd Fonts** icons, the
  **KaTeX** fonts, the **SCOWL** spelling dictionary and **spellbook** (MPL-2.0). Its terminal is drawn by
  **OpenTUI** (MIT), which builds on **Ghostty** (MIT) and links **FFmpeg** (LGPL-2.1); those sources are
  named in the source offer. Code is highlighted there by
  **tree-sitter** grammars (MIT) with **nvim-treesitter** queries (Apache-2.0).

## Data, fonts and artwork

- **GeoNames** (CC BY 4.0) gives place names for photo locations; **Natural Earth** (public domain)
  draws the world map.
- **DM Sans** (SIL Open Font License 1.1), **Liberation**, **DejaVu** and **Noto** fonts, and **Lucide**
  icons (ISC).
- The Alpenlicht illustration and the Lumen logos and app icons are Lumen's own work and covered by
  Lumen's license.

If we have missed you, or a credit or license note is wrong, please open an issue in this
repository's issue tracker and we will fix it. Security problems go to the private channel in
`SECURITY.md`.

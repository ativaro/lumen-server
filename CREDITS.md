# Open-source credits

Lumen Server stands on the work of many people and projects. Thank you to the authors of everything
named here, and to all the others whose work is part of our images.

This page names the most important ones in plain words. The complete inventory with versions and
license texts is in `THIRD_PARTY_NOTICES.md` and in the `licenses/` folder. The source code of the GPL,
LGPL and MPL programs that ship in our images is offered in `licenses/SOURCE-OFFER.txt`.

## Models

- **U2-Net** (Xuebin Qin and co-authors, code Apache-2.0) cuts the subject out of a photo. Shipped
  today; being replaced by **BiRefNet_lite** (Zheng Peng and contributors, MIT) in an upcoming release.
- **CLIP ViT-B/32** (trained on LAION-2B with OpenCLIP, MIT) tells what a photo shows, so that photos can
  be sorted into categories. Shipped today; being replaced by **SigLIP 2** (Google, Apache-2.0) in an
  upcoming release.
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
- **FFmpeg** with x264, x265 and Xvid (GPL) and **libheif** with **libde265** (LGPL) read and write
  photos and videos. Video formats such as H.264 and H.265 are covered by patents in some countries.
  The programs' licenses are met by our source offer; patent licenses are a separate matter that we do
  not grant. We ship these programs in the form Debian builds them.
- **OpenCode** (MIT) is our coding agent engine. It runs on the **Bun** runtime, which contains
  **JavaScriptCore** and **WebCore** (LGPL-2), **tinycc** (LGPL-2.1) and other libraries. Their source
  code is part of our source package set, and `licenses/SOURCE-OFFER.txt` says how to get it and how to
  replace a library.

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

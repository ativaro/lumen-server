# Lumen Compose: Qt, fonts and source access

Lumen's offline PDF child dynamically uses Qt for Python 6.12.0 under the
applicable LGPLv3 terms. It contains no QtPdf, QML, Designer or related tools.
`deploy/compose_qt_runtime.py` selects the actual ELF dependency closure of the
QtCore, QtGui and QtWidgets bindings plus offscreen and JPEG plugins. It removes
unneeded files **in the same installation layer**, without editing the retained
upstream binaries or Python files. `/app/compose-qt-runtime.json` inventories the
retained files and system libraries; it is not a runtime integrity restriction.

## Included notices

- `pyside-shiboken/`: unchanged license/attribution files from the official
  pyside-setup 6.12.0 source archive, including LGPLv3 and GPL license texts.
- `qtbase/`: unchanged license/attribution files from the official Qt Base 6.12.0
  source archive. This upstream notice set also documents components outside
  Lumen's selected runtime; the image manifest identifies what is included.
- `ICU-73.2-LICENSE`: the unchanged Unicode/ICU notices for the bundled ICU 73.2
  libraries. These use permissive terms, independently of Qt's LGPL terms.
- `debian/*/copyright`: the actual Debian package notices for the runtime's
  system-library closure and fonts. Versions are in `debian-packages.json`.
  Liberation2 and this selected Noto package use OFL1.1; DejaVu uses its
  Bitstream/public-domain terms. Do not infer licenses from other Noto packages.

The Lumen EULA, especially section5, does not replace these terms. It does not
restrict the corresponding-source, library modification/replacement,
redistribution, relinking or debugging rights required by those licenses.
The presence of GPL texts in this notice set is not a claim that a GPL-only Qt
module is linked into Lumen. Lumen's own code is not relicensed by this document.

## Included corresponding source

`SOURCES.json` identifies the exact upstream source archives, HTTPS locations and
SHA256 values. These two archives cover Qt Base6.12.0 and PySide/Shiboken6.12.0;
they include upstream build instructions. The ICU source tag is recorded too.
The deployment repository contains the Lumen build selection script and pinned
requirements needed to reproduce its packaging changes.

The matching image includes both complete archives at
`/app/licenses/qt/sources/`, readable by the same UID10001 as the application.
The Dockerfile retrieves them using fixed SHA256 checksums. This makes source
access independent of an external service, a separate account or a later
request to the distributor. The build selector, Dockerfile and Python dependency
pins are included at `/app/licenses/qt/build/`; upstream retained file contents
are unmodified. The notice and source-pin files remain under
`/app/licenses/compose-qt/`.

Keep these sources, recipes and notices with any matching redistributed image.
This supplies the recorded source set; it is not a blanket legal certification
of unrelated dependencies, downstream changes or future distributions.

The archives recorded for this release are:

| Archive | SHA256 |
|---|---|
| qtbase-everywhere-src-6.12.0.tar.xz | a951bd163c7b80fc6b8c88d7668fb56abf91c152373e13c10666763238131307 |
| pyside-setup-everywhere-src-6.12.0.tar.xz | 099c1a597cf33c1b000e11cf68a0b82d216fb802bf81726efc720394f10c7751 |

Official URLs are in `SOURCES.json`. The same files are already included in the
image; verify them against these hashes after extraction. Do not substitute
another Qt release while retaining this manifest or its notices.

## Replacing or rebuilding the libraries

The libraries are ordinary files under
`/usr/local/lib/python3.14/site-packages/PySide6` and `shiboken6`. The application
uses dynamic libraries; there is no secret key or signature check that prevents
running compatible modified libraries. The source distributions above contain
the Qt and Qt for Python build instructions. Build compatible Qt6.12/Python3.14
libraries with the same shared-library sonames and retain their required
licenses. To test a replacement without changing Lumen's own code, use a derived
container image, for example:

```dockerfile
FROM your-qualified-lumen-image
USER 0:0
COPY PySide6/ /usr/local/lib/python3.14/site-packages/PySide6/
COPY shiboken6/ /usr/local/lib/python3.14/site-packages/shiboken6/
USER 10001:10001
```

Alternatively mount those replacement directories read-only when starting the
container. Include all dependencies of the changed libraries. Replacement
rights are not limited to byte-identical files from this release. Lumen's build
hashes and closure assertions verify the distributed baseline; a recipient can
adjust its build files for a modified compatible library. Run the PDF/process
checks and qualify the resulting image before trusting it with documents.

For the distributed baseline, build from the Lumen source with
`docker build -f deploy/Dockerfile .`. That full build also includes Lumen's other
media components. The PDF runtime is limited to the libraries listed above;
installing all PySide Addons or copying a developer's site-packages directory is
not an equivalent qualified build.

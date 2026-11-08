package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"hash/crc32"
	"image"
	"image/color"
	"image/gif"
	"image/jpeg"
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/disintegration/imaging"
)

func TestVerifyImageReadsOnlyBoundedRasterData(t *testing.T) {
	for _, format := range []string{"png", "jpeg", "gif"} {
		var data bytes.Buffer
		img := image.NewNRGBA(image.Rect(0, 0, 4, 3))
		var err error
		switch format {
		case "png":
			err = png.Encode(&data, img)
		case "jpeg":
			err = jpeg.Encode(&data, img, nil)
		case "gif":
			err = gif.Encode(&data, img, nil)
		}
		if err != nil {
			t.Fatal(err)
		}
		metadata, err := verifyImage(bytes.NewReader(data.Bytes()))
		if err != nil || metadata.Width != 4 || metadata.Height != 3 || metadata.Format != format {
			t.Fatalf("valid %s rejected: %v", format, err)
		}
		if _, err := verifyImage(bytes.NewReader(data.Bytes()[:data.Len()/2])); err == nil {
			t.Fatalf("truncated %s accepted", format)
		}
	}
	var valid bytes.Buffer
	png.Encode(&valid, image.NewNRGBA(image.Rect(0, 0, 1, 1)))
	large := append([]byte(nil), valid.Bytes()...)
	binary.BigEndian.PutUint32(large[16:20], 100000)
	binary.BigEndian.PutUint32(large[20:24], 100000)
	binary.BigEndian.PutUint32(large[29:33], crc32.ChecksumIEEE(large[12:29]))
	for _, data := range [][]byte{nil, []byte("not an image"), large, make([]byte, 10*1024*1024+1)} {
		if _, err := verifyImage(bytes.NewReader(data)); err == nil {
			t.Fatal("unbounded or invalid image accepted")
		}
	}
}

func TestEditUsesDedicatedWorkingRasterAndEnhancedKeepsItsOwnOutput(t *testing.T) {
	dir := t.TempDir()
	original := filepath.Join(dir, "original")
	source := []byte("synthetic opaque HEIC original")
	os.WriteFile(original, source, 0600)
	var raster bytes.Buffer
	png.Encode(&raster, image.NewNRGBA(image.Rect(0, 0, 80, 40)))
	os.WriteFile(filepath.Join(dir, "edit-source.png"), raster.Bytes(), 0600)
	metadata, _ := json.Marshal(Metadata{Width: 8000, Height: 4000, Format: "heif"})
	os.WriteFile(filepath.Join(dir, "edit-source.json"), metadata, 0600)
	os.WriteFile(filepath.Join(dir, "recipe.json"), []byte(`{"rotation":1,"width":50,"height":100}`), 0600)
	result, err := process(original, dir)
	if err != nil || result.Width != 20 || result.Height != 80 || result.Format != "png" {
		t.Fatalf("working raster not edited: %+v %v", result, err)
	}
	after, _ := os.ReadFile(original)
	if !bytes.Equal(source, after) {
		t.Fatal("original modified")
	}
	// Enhanced output is already edited; an old input raster must never replace it.
	os.Remove(filepath.Join(dir, "recipe.json"))
	var enhanced bytes.Buffer
	png.Encode(&enhanced, image.NewNRGBA(image.Rect(0, 0, 160, 80)))
	variant := filepath.Join(dir, "model-result.png")
	os.WriteFile(variant, enhanced.Bytes(), 0600)
	result, err = process(variant, dir)
	if err != nil || result.Width != 160 || result.Height != 80 {
		t.Fatalf("model output replaced by source: %+v %v", result, err)
	}
}

func TestEditMirrorWarmthAndBoundedStraighten(t *testing.T) {
	img := image.NewNRGBA(image.Rect(0, 0, 100, 60))
	for y := 0; y < 60; y++ {
		for x := 0; x < 100; x++ {
			img.SetNRGBA(x, y, color.NRGBA{100, 100, 100, 128})
		}
	}
	edited, err := edit(img, []byte(`{"width":100,"height":100,"straighten":15,"warmth":20}`))
	if err != nil || edited.Bounds().Dx() >= 100 || edited.Bounds().Dy() >= 60 {
		t.Fatalf("invalid straighten: %v", err)
	}
	for y := 0; y < edited.Bounds().Dy(); y++ {
		for x := 0; x < edited.Bounds().Dx(); x++ {
			pixel := color.NRGBAModel.Convert(edited.At(x, y)).(color.NRGBA)
			if pixel != (color.NRGBA{112, 102, 88, 128}) {
				t.Fatalf("color or edge alpha lost: %+v", pixel)
			}
		}
	}
	img.SetNRGBA(0, 0, color.NRGBA{255, 0, 0, 255})
	flipped, err := edit(img, []byte(`{"width":100,"height":100,"flip_horizontal":true}`))
	if err != nil || color.NRGBAModel.Convert(flipped.At(99, 0)).(color.NRGBA).R != 255 {
		t.Fatal("mirror failed")
	}
	for _, recipe := range []string{`{"width":100,"height":100,"straighten":16}`, `{"width":100,"height":100,"warmth":51}`} {
		if _, err := edit(img, []byte(recipe)); err == nil {
			t.Fatal("out-of-range adjustment accepted")
		}
	}
}

func TestProcessPreservesSourceAndOrientsPreviews(t *testing.T) {
	for _, orientation := range []byte{6, 8} {
		dir := t.TempDir()
		img := image.NewNRGBA(image.Rect(0, 0, 40, 20))
		for y := 0; y < 20; y++ {
			for x := 0; x < 40; x++ {
				if x < 20 {
					img.Set(x, y, color.White)
				} else {
					img.Set(x, y, color.Black)
				}
			}
		}
		var buffer bytes.Buffer
		if err := jpeg.Encode(&buffer, img, &jpeg.Options{Quality: 100}); err != nil {
			t.Fatal(err)
		}
		// Pictus orientation regression: a minimal little-endian EXIF APP1 block.
		exif := []byte{'E', 'x', 'i', 'f', 0, 0, 'I', 'I', 0x2a, 0, 8, 0, 0, 0, 1, 0, 0x12, 1, 3, 0, 1, 0, 0, 0, orientation, 0, 0, 0, 0, 0, 0, 0}
		source := append([]byte{}, buffer.Bytes()[:2]...)
		source = append(source, 0xff, 0xe1, 0, byte(len(exif)+2))
		source = append(source, exif...)
		source = append(source, buffer.Bytes()[2:]...)
		path := filepath.Join(dir, "original.jpg")
		if err := os.WriteFile(path, source, 0600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "ocr.request"), nil, 0600); err != nil {
			t.Fatal(err)
		}
		metadata, err := process(path, dir)
		if err != nil {
			t.Fatal(err)
		}
		if metadata.Width != 20 || metadata.Height != 40 {
			t.Fatalf("orientation lost: %+v", metadata)
		}
		for _, name := range []string{"thumbnail.jpg", "preview.jpg", "ocr.png"} {
			f, err := os.Open(filepath.Join(dir, name))
			if err != nil {
				t.Fatal(err)
			}
			out, _, err := image.Decode(f)
			f.Close()
			if err != nil {
				t.Fatal(err)
			}
			top := color.GrayModel.Convert(out.At(10, 10)).(color.Gray).Y
			if (orientation == 6 && top < 220) || (orientation == 8 && top > 35) {
				t.Fatalf("incorrect rotation: %d %d", orientation, top)
			}
		}
		after, _ := os.ReadFile(path)
		if sha256.Sum256(after) != sha256.Sum256(source) {
			t.Fatal("source modified")
		}
	}
}

func TestProcessBoundsFormatsAndTransparentPNG(t *testing.T) {
	dir := t.TempDir()
	var buffer bytes.Buffer
	if err := png.Encode(&buffer, image.NewNRGBA(image.Rect(0, 0, 800, 600))); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "original.png")
	if err := os.WriteFile(path, buffer.Bytes(), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := process(path, dir); err != nil {
		t.Fatal(err)
	}
	f, _ := os.Open(filepath.Join(dir, "thumbnail.jpg"))
	img, err := jpeg.Decode(f)
	f.Close()
	if err != nil {
		t.Fatal(err)
	}
	if img.Bounds().Dx() > 320 || img.Bounds().Dy() > 320 {
		t.Fatal("unbounded thumbnail")
	}
	if color.GrayModel.Convert(img.At(0, 0)).(color.Gray).Y-color.GrayModel.Convert(img.At(20, 0)).(color.Gray).Y < 25 {
		t.Fatal("transparent PNG needs a visible checkerboard")
	}
	for _, input := range [][]byte{[]byte("<svg/>"), []byte("broken jpeg"), buffer.Bytes()[:20]} {
		os.WriteFile(path, input, 0600)
		if _, err := process(path, dir); err == nil {
			t.Fatal("invalid image accepted")
		}
	}
	oversized := append([]byte{}, buffer.Bytes()...)
	binary.BigEndian.PutUint32(oversized[16:20], 100000)
	binary.BigEndian.PutUint32(oversized[20:24], 100000)
	binary.BigEndian.PutUint32(oversized[29:33], crc32.ChecksumIEEE(oversized[12:29]))
	os.WriteFile(path, oversized, 0600)
	if _, err := process(path, dir); err == nil || err.Error() != "resource_budget" {
		t.Fatalf("unbounded decode: %v", err)
	}
}

func TestEditRotationCropColorsAlphaAndProfiles(t *testing.T) {
	img := image.NewNRGBA(image.Rect(0, 0, 4, 2))
	for y := 0; y < 2; y++ {
		for x := 0; x < 4; x++ {
			img.SetNRGBA(x, y, color.NRGBA{R: uint8(20 + x*40), G: 100, B: 180, A: 128})
		}
	}
	edited, err := edit(img, []byte(`{"rotation":1,"width":50,"height":100,"saturation":-100}`))
	if err != nil || edited.Bounds().Dx() != 1 || edited.Bounds().Dy() != 4 {
		t.Fatalf("wrong edited bounds: %v", err)
	}
	c := color.NRGBAModel.Convert(edited.At(0, 0)).(color.NRGBA)
	if c.R != c.G || c.G != c.B || c.A != 128 {
		t.Fatalf("color/alpha lost: %+v", c)
	}
	for _, bad := range []string{`{"width":0,"height":100}`, `{"x":90,"width":20,"height":100}`, `{"width":100,"height":100,"rotation":4}`} {
		if _, err := edit(img, []byte(bad)); err == nil {
			t.Fatal("invalid recipe accepted")
		}
	}
	var buffer bytes.Buffer
	png.Encode(&buffer, img)
	dir := t.TempDir()
	path := filepath.Join(dir, "original")
	os.WriteFile(path, buffer.Bytes(), 0600)
	os.WriteFile(filepath.Join(dir, "recipe.json"), []byte(`{"width":100,"height":100}`), 0600)
	if _, err := process(path, dir); err != nil {
		t.Fatal(err)
	}
	after, _ := os.ReadFile(path)
	if !bytes.Equal(after, buffer.Bytes()) {
		t.Fatal("original changed")
	}
	variant, err := os.Open(filepath.Join(dir, "variant.png"))
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := png.Decode(variant)
	variant.Close()
	if err != nil {
		t.Fatal(err)
	}
	if color.NRGBAModel.Convert(decoded.At(0, 0)).(color.NRGBA) != img.NRGBAAt(0, 0) {
		t.Fatal("export differs from pixel recipe")
	}
	// A gamma chunk must fail visibly until managed-color editing is qualified.
	raw := buffer.Bytes()
	chunk := make([]byte, 16)
	binary.BigEndian.PutUint32(chunk, 4)
	copy(chunk[4:8], "gAMA")
	binary.BigEndian.PutUint32(chunk[8:12], 100000)
	binary.BigEndian.PutUint32(chunk[12:], crc32.ChecksumIEEE(chunk[4:12]))
	profiled := append(append(append([]byte{}, raw[:33]...), chunk...), raw[33:]...)
	other := t.TempDir()
	os.WriteFile(filepath.Join(other, "original"), profiled, 0600)
	os.WriteFile(filepath.Join(other, "recipe.json"), []byte(`{"width":100,"height":100}`), 0600)
	if _, err := process(filepath.Join(other, "original"), other); err == nil || err.Error() != "color_profile" {
		t.Fatalf("unmanaged color accepted: %v", err)
	}
}

func TestMaskPreservesHiddenRGBAndRejectsUnboundedWork(t *testing.T) {
	img := image.NewNRGBA(image.Rect(0, 0, 100, 100))
	img.SetNRGBA(50, 50, color.NRGBA{R: 47, G: 123, B: 211, A: 0})
	restored, err := mask(img, []MaskMark{{X: 50, Y: 50, Radius: 2, Visible: true}})
	if err != nil {
		t.Fatal(err)
	}
	c := restored.(*image.NRGBA).NRGBAAt(50, 50)
	if c != (color.NRGBA{R: 47, G: 123, B: 211, A: 255}) {
		t.Fatalf("restore lost hidden RGB: %v", c)
	}
	erased, err := mask(restored, []MaskMark{{X: 50, Y: 50, Radius: 2, Visible: false}})
	if err != nil {
		t.Fatal(err)
	}
	if erased.(*image.NRGBA).NRGBAAt(50, 50).A != 0 || restored.(*image.NRGBA).NRGBAAt(50, 50).A != 255 {
		t.Fatal("mask modified source or failed to erase")
	}
	var buf bytes.Buffer
	png.Encode(&buf, erased)
	decoded, err := png.Decode(&buf)
	if err != nil {
		t.Fatal(err)
	}
	again, err := mask(decoded, []MaskMark{{X: 50, Y: 50, Radius: 2, Visible: true}})
	if err != nil || again.(*image.NRGBA).NRGBAAt(50, 50) != c {
		t.Fatal("PNG roundtrip lost recoverable RGB")
	}
	if _, err := mask(img, []MaskMark{{X: 101, Y: 0, Radius: 2}}); err == nil {
		t.Fatal("invalid coordinate accepted")
	}
	large := image.NewNRGBA(image.Rect(0, 0, 2800, 2800))
	marks := make([]MaskMark, 1000)
	for i := range marks {
		marks[i] = MaskMark{X: 50, Y: 50, Radius: 10}
	}
	if _, err := mask(large, marks); err == nil {
		t.Fatal("unbounded brush work accepted")
	}
}

func TestComparisonHashSeparatesStructureAndIgnoresEncodingScale(t *testing.T) {
	img := image.NewNRGBA(image.Rect(0, 0, 180, 180))
	bright := image.NewNRGBA(img.Bounds())
	other := image.NewNRGBA(img.Bounds())
	for y := 0; y < 180; y++ {
		for x := 0; x < 180; x++ {
			v := uint8(30 + (x/20*37+y/20*71)%160)
			img.SetNRGBA(x, y, color.NRGBA{v, v, v, 255})
			bright.SetNRGBA(x, y, color.NRGBA{v + 20, v + 20, v + 20, 255})
			z := uint8(30 + (x/20*13+y/20*29)%160)
			other.SetNRGBA(x, y, color.NRGBA{z, z, z, 255})
		}
	}
	a, b, c := comparisonHash(img), comparisonHash(bright), comparisonHash(other)
	distance := func(a, b string) int {
		n := 0
		for i := range a {
			if a[i] != b[i] {
				n++
			}
		}
		return n
	}
	if len(a) != 128 || len(b) != 128 || len(c) != 128 || distance(a, b) > 10 || distance(a, c) <= 10 {
		t.Fatalf("unexpected visual distances: %d/%d", distance(a, b), distance(a, c))
	}
	var encoded bytes.Buffer
	if err := jpeg.Encode(&encoded, imaging.Resize(img, 90, 90, imaging.Lanczos), &jpeg.Options{Quality: 65}); err != nil {
		t.Fatal(err)
	}
	decoded, err := jpeg.Decode(&encoded)
	if err != nil {
		t.Fatal(err)
	}
	if value := comparisonHash(decoded); len(value) != 128 || distance(a, value) > 10 {
		t.Fatal("scaled JPEG lost similarity")
	}
	if comparisonHash(image.NewNRGBA(image.Rect(0, 0, 64, 64))) != "" {
		t.Fatal("empty transparent photos must not form similarity candidates")
	}
}

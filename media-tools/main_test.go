package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"hash/crc32"
	"image"
	"image/color"
	"image/jpeg"
	"image/png"
	"os"
	"path/filepath"
	"testing"
)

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
		metadata, err := process(path, dir)
		if err != nil {
			t.Fatal(err)
		}
		if metadata.Width != 20 || metadata.Height != 40 {
			t.Fatalf("orientation lost: %+v", metadata)
		}
		for _, name := range []string{"thumbnail.jpg", "preview.jpg"} {
			f, err := os.Open(filepath.Join(dir, name))
			if err != nil {
				t.Fatal(err)
			}
			out, err := jpeg.Decode(f)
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
	if color.GrayModel.Convert(img.At(0, 0)).(color.Gray).Y < 245 {
		t.Fatal("transparent PNG needs white matte")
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
	if _, err := process(path, dir); err == nil || err.Error() != "pixel_limit" {
		t.Fatalf("unbounded decode: %v", err)
	}
}

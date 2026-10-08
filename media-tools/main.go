// Lumen's bounded JPEG/PNG processor, adapted from Pictus 9c53210 media/thumb.go
// and media/exif.go. It has no database, credentials or HTTP interface.
package main

import (
	"encoding/json"
	"errors"
	"image"
	"image/color"
	"image/draw"
	"image/jpeg"
	_ "image/png"
	"math"
	"os"
	"path/filepath"
	"strings"

	"github.com/disintegration/imaging"
	"github.com/rwcarlsen/goexif/exif"
)

type Metadata struct {
	Width         int      `json:"width"`
	Height        int      `json:"height"`
	Format        string   `json:"format"`
	Make          string   `json:"make,omitempty"`
	Model         string   `json:"model,omitempty"`
	CapturedLocal string   `json:"captured_local,omitempty"`
	Latitude      *float64 `json:"latitude,omitempty"`
	Longitude     *float64 `json:"longitude,omitempty"`
}

func process(source, directory string) (Metadata, error) {
	var metadata Metadata
	f, err := os.Open(source)
	if err != nil {
		return metadata, errors.New("source_unavailable")
	}
	defer f.Close()
	stat, err := f.Stat()
	if err != nil || !stat.Mode().IsRegular() || stat.Size() > 64*1024*1024 {
		return metadata, errors.New("source_limit")
	}
	config, format, err := image.DecodeConfig(f)
	if err != nil || (format != "jpeg" && format != "png") {
		return metadata, errors.New("invalid_image")
	}
	if config.Width <= 0 || config.Height <= 0 || int64(config.Width)*int64(config.Height) > 40000000 {
		return metadata, errors.New("pixel_limit")
	}
	f.Seek(0, 0)
	img, err := imaging.Decode(f, imaging.AutoOrientation(true))
	if err != nil {
		return metadata, errors.New("invalid_image")
	}
	metadata.Width, metadata.Height, metadata.Format = img.Bounds().Dx(), img.Bounds().Dy(), format
	for _, variant := range []struct {
		name string
		size int
	}{{"thumbnail.jpg", 320}, {"preview.jpg", 2048}} {
		// Decode once; use Pictus' bounded, aspect-preserving resize and atomic publish.
		resized := imaging.Fit(img, variant.size, variant.size, imaging.Lanczos)
		matte := image.NewRGBA(resized.Bounds())
		draw.Draw(matte, matte.Bounds(), image.NewUniform(color.White), image.Point{}, draw.Src)
		draw.Draw(matte, matte.Bounds(), resized, image.Point{}, draw.Over)
		if err := writeJPEG(filepath.Join(directory, variant.name), matte); err != nil {
			return metadata, errors.New("output_unavailable")
		}
	}
	if format == "jpeg" {
		f.Seek(0, 0)
		if data, err := exif.Decode(f); err == nil {
			value := func(name exif.FieldName) string {
				tag, err := data.Get(name)
				if err != nil {
					return ""
				}
				text := strings.Trim(strings.TrimSpace(tag.String()), "\"")
				if len(text) > 256 {
					return ""
				}
				return text
			}
			metadata.Make, metadata.Model = value(exif.Make), value(exif.Model)
			// EXIF may omit timezone. Preserve the wall time without inventing UTC.
			metadata.CapturedLocal = value(exif.DateTimeOriginal)
			if lat, lon, err := data.LatLong(); err == nil && !math.IsNaN(lat) && !math.IsNaN(lon) && math.Abs(lat) <= 90 && math.Abs(lon) <= 180 {
				metadata.Latitude, metadata.Longitude = &lat, &lon
			}
		}
	}
	return metadata, nil
}

func writeJPEG(destination string, img image.Image) error {
	f, err := os.CreateTemp(filepath.Dir(destination), ".preview-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	err = jpeg.Encode(f, img, &jpeg.Options{Quality: 84})
	if err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), destination)
}

func main() {
	if len(os.Args) != 3 {
		os.Exit(2)
	}
	metadata, err := process(os.Args[1], os.Args[2])
	if err != nil {
		json.NewEncoder(os.Stdout).Encode(map[string]string{"error": err.Error()})
		os.Exit(1)
	}
	if json.NewEncoder(os.Stdout).Encode(metadata) != nil {
		os.Exit(1)
	}
}

// Lumen's bounded JPEG/PNG processor, adapted from Pictus 9c53210 media/thumb.go
// and media/exif.go. It has no database, credentials or HTTP interface.
package main

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"image"
	"image/color"
	"image/draw"
	"image/jpeg"
	"image/png"
	"io"
	"math"
	"os"
	"path/filepath"
	"strings"

	"github.com/disintegration/imaging"
	"github.com/rwcarlsen/goexif/exif"
	_ "golang.org/x/image/webp"
)

type Metadata struct {
	ComparisonVersion int      `json:"comparison_version"`
	ComparisonHash    string   `json:"comparison_hash"`
	Width             int      `json:"width"`
	Height            int      `json:"height"`
	Format            string   `json:"format"`
	Make              string   `json:"make,omitempty"`
	Model             string   `json:"model,omitempty"`
	CapturedLocal     string   `json:"captured_local,omitempty"`
	Latitude          *float64 `json:"latitude,omitempty"`
	Longitude         *float64 `json:"longitude,omitempty"`
}

func process(source, directory string) (Metadata, error) {
	var metadata Metadata
	f, err := os.Open(source)
	if err != nil {
		return metadata, errors.New("source_unavailable")
	}
	defer f.Close()
	stat, err := f.Stat()
	if err != nil || !stat.Mode().IsRegular() {
		return metadata, errors.New("source_limit")
	}
	config, format, err := image.DecodeConfig(f)
	native := err == nil && (format == "jpeg" || format == "png")
	decode := f
	prepared := false
	working := "preview-source"
	if _, recipeErr := os.Stat(filepath.Join(directory, "recipe.json")); recipeErr == nil {
		if _, editErr := os.Stat(filepath.Join(directory, "edit-source.json")); editErr == nil {
			working = "edit-source"
		}
	}
	if data, readErr := os.ReadFile(filepath.Join(directory, working+".json")); readErr == nil {
		if len(data) > 1024 || json.Unmarshal(data, &metadata) != nil || metadata.Width <= 0 || metadata.Height <= 0 ||
			!previewFormat(metadata.Format) {
			return metadata, errors.New("invalid_image")
		}
		if native && (metadata.Format != format || !((metadata.Width == config.Width && metadata.Height == config.Height) || (metadata.Width == config.Height && metadata.Height == config.Width))) {
			return metadata, errors.New("invalid_image")
		}
		decode, err = os.Open(filepath.Join(directory, working+".png"))
		if err != nil {
			return metadata, errors.New("invalid_image")
		}
		defer decode.Close()
		working, _, err := image.DecodeConfig(decode)
		if err != nil || working.Width <= 0 || working.Height <= 0 || int64(working.Width)*int64(working.Height) > 8000000 {
			return metadata, errors.New("resource_budget")
		}
		prepared = true
		format = metadata.Format
	} else if !os.IsNotExist(readErr) {
		return metadata, errors.New("invalid_image")
	} else if !native || config.Width <= 0 || config.Height <= 0 {
		return metadata, errors.New("invalid_image")
	} else if int64(config.Width)*int64(config.Height) > (1024*1024*1024)/16 {
		// Full-resolution edits need pixels; previews use the pre-decoded working raster.
		return metadata, errors.New("resource_budget")
	}
	decode.Seek(0, 0)
	img, err := imaging.Decode(decode, imaging.AutoOrientation(!prepared))
	if err != nil {
		return metadata, errors.New("invalid_image")
	}
	if !prepared {
		metadata.Width, metadata.Height, metadata.Format = img.Bounds().Dx(), img.Bounds().Dy(), format
	}
	edited := false
	if recipe, readErr := os.ReadFile(filepath.Join(directory, "recipe.json")); readErr == nil {
		colorSource, colorFormat := f, format
		if prepared {
			colorSource, colorFormat = decode, "png"
		}
		if unmanagedColor(colorSource, colorFormat) {
			return metadata, errors.New("color_profile")
		}
		img, err = edit(img, recipe)
		if err != nil {
			return metadata, err
		}
		out, err := os.OpenFile(filepath.Join(directory, "variant.png"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return metadata, errors.New("output_unavailable")
		}
		err = png.Encode(out, img)
		closeErr := out.Close()
		if err != nil || closeErr != nil {
			return metadata, errors.New("output_unavailable")
		}
		metadata.Width, metadata.Height, metadata.Format = img.Bounds().Dx(), img.Bounds().Dy(), "png"
		edited = true
	} else if !os.IsNotExist(readErr) {
		return metadata, errors.New("invalid_recipe")
	}

	if _, err := os.Stat(filepath.Join(directory, "ocr.request")); err == nil {
		scale := math.Min(1, math.Sqrt(8000000/float64(img.Bounds().Dx()*img.Bounds().Dy())))
		normalized := imaging.Resize(img, max(1, int(float64(img.Bounds().Dx())*scale)), max(1, int(float64(img.Bounds().Dy())*scale)), imaging.Lanczos)
		matte := image.NewRGBA(normalized.Bounds())
		draw.Draw(matte, matte.Bounds(), image.NewUniform(color.White), image.Point{}, draw.Src)
		draw.Draw(matte, matte.Bounds(), normalized, image.Point{}, draw.Over)
		output, err := os.OpenFile(filepath.Join(directory, "ocr.png"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return metadata, errors.New("output_unavailable")
		}
		err = png.Encode(output, matte)
		closeErr := output.Close()
		if err != nil || closeErr != nil {
			return metadata, errors.New("output_unavailable")
		}
	}
	metadata.ComparisonVersion, metadata.ComparisonHash = 1, comparisonHash(img)
	for _, variant := range []struct {
		name string
		size int
	}{{"thumbnail.jpg", 320}, {"preview.jpg", 2048}} {
		// Decode once; use Pictus' bounded, aspect-preserving resize and atomic publish.
		resized := imaging.Fit(img, variant.size, variant.size, imaging.Lanczos)
		matte := image.NewRGBA(resized.Bounds())
		for y := 0; y < matte.Bounds().Dy(); y += 16 {
			for x := 0; x < matte.Bounds().Dx(); x += 16 {
				shade := uint8(225)
				if (x/16+y/16)%2 != 0 {
					shade = 189
				}
				draw.Draw(matte, image.Rect(x, y, x+16, y+16), image.NewUniform(color.Gray{Y: shade}), image.Point{}, draw.Src)
			}
		}
		draw.Draw(matte, matte.Bounds(), resized, image.Point{}, draw.Over)
		if err := writeJPEG(filepath.Join(directory, variant.name), matte); err != nil {
			return metadata, errors.New("output_unavailable")
		}
	}
	if format == "jpeg" && !edited {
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

func previewFormat(format string) bool {
	switch format {
	case "jpeg", "png", "gif", "bmp", "tiff", "webp", "heif", "avif", "jxl", "raw", "video":
		return true
	}
	return false
}

// Preserve originals with unqualified color spaces instead of silently stripping their profile.
func unmanagedColor(f *os.File, format string) bool {
	if format == "png" {
		f.Seek(8, 0)
		for {
			var h [8]byte
			if _, err := io.ReadFull(f, h[:]); err != nil {
				return true
			}
			n := int64(binary.BigEndian.Uint32(h[:4]))
			kind := string(h[4:])
			if n > 64*1024*1024 {
				return true
			}
			if kind == "iCCP" || kind == "cHRM" || kind == "gAMA" {
				return true
			}
			if kind == "IHDR" {
				var data [13]byte
				if n != 13 {
					return true
				}
				if _, err := io.ReadFull(f, data[:]); err != nil || data[8] > 8 {
					return true
				}
				n = 0
			}
			if kind == "IEND" {
				return false
			}
			if _, err := io.CopyN(io.Discard, f, n+4); err != nil {
				return true
			}
		}
	}
	f.Seek(2, 0)
	for {
		var marker [2]byte
		if _, err := io.ReadFull(f, marker[:]); err != nil || marker[0] != 0xff {
			return true
		}
		for marker[1] == 0xff {
			if _, err := io.ReadFull(f, marker[1:]); err != nil {
				return true
			}
		}
		if marker[1] == 0xda || marker[1] == 0xd9 {
			return false
		}
		var size [2]byte
		if _, err := io.ReadFull(f, size[:]); err != nil {
			return true
		}
		n := int64(binary.BigEndian.Uint16(size[:])) - 2
		if n < 0 {
			return true
		}
		if marker[1] == 0xe2 && n >= 12 {
			var tag [12]byte
			if _, err := io.ReadFull(f, tag[:]); err != nil {
				return true
			}
			if string(tag[:]) == "ICC_PROFILE\x00" {
				return true
			}
			n -= 12
		}
		if _, err := io.CopyN(io.Discard, f, n); err != nil {
			return true
		}
	}
}

type MaskMark struct {
	X       float64 `json:"x"`
	Y       float64 `json:"y"`
	Radius  float64 `json:"radius"`
	Visible bool    `json:"visible"`
}

type Recipe struct {
	Operation      string     `json:"operation"`
	Marks          []MaskMark `json:"marks"`
	Rotation       int        `json:"rotation"`
	X              float64    `json:"x"`
	Y              float64    `json:"y"`
	Width          float64    `json:"width"`
	Height         float64    `json:"height"`
	Brightness     float64    `json:"brightness"`
	Contrast       float64    `json:"contrast"`
	Saturation     float64    `json:"saturation"`
	FlipHorizontal bool       `json:"flip_horizontal"`
	Warmth         float64    `json:"warmth"`
	Straighten     float64    `json:"straighten"`
}

func edit(img image.Image, raw []byte) (image.Image, error) {
	var r Recipe
	if len(raw) > 128*1024 || json.Unmarshal(raw, &r) != nil || r.Rotation < 0 || r.Rotation > 3 || r.X < 0 || r.Y < 0 || r.Width <= 0 || r.Height <= 0 || r.X+r.Width > 100 || r.Y+r.Height > 100 || math.Abs(r.Brightness) > 50 || math.Abs(r.Contrast) > 50 || math.Abs(r.Saturation) > 100 || math.Abs(r.Warmth) > 50 || math.Abs(r.Straighten) > 15 {
		return nil, errors.New("invalid_recipe")
	}
	if r.Operation == "mask" {
		return mask(img, r.Marks)
	}
	switch r.Rotation {
	case 1:
		img = imaging.Rotate270(img)
	case 2:
		img = imaging.Rotate180(img)
	case 3:
		img = imaging.Rotate90(img)
	}
	if r.FlipHorizontal {
		img = imaging.FlipH(img)
	}
	if r.Straighten != 0 {
		var err error
		img, err = straighten(img, r.Straighten)
		if err != nil {
			return nil, err
		}
	}
	w, h := float64(img.Bounds().Dx()), float64(img.Bounds().Dy())
	rect := image.Rect(int(math.Round(w*r.X/100)), int(math.Round(h*r.Y/100)), int(math.Round(w*(r.X+r.Width)/100)), int(math.Round(h*(r.Y+r.Height)/100)))
	if rect.Dx() < 1 || rect.Dy() < 1 {
		return nil, errors.New("invalid_recipe")
	}
	img = imaging.Crop(img, rect)
	if r.Brightness != 0 {
		img = imaging.AdjustBrightness(img, r.Brightness)
	}
	if r.Contrast != 0 {
		img = imaging.AdjustContrast(img, r.Contrast)
	}
	if r.Saturation != 0 {
		img = imaging.AdjustSaturation(img, r.Saturation)
	}
	if r.Warmth != 0 {
		pixels := imaging.Clone(img)
		for i := 0; i < len(pixels.Pix); i += 4 {
			for c, shift := range []float64{0.6, 0.08, -0.6} {
				pixels.Pix[i+c] = uint8(math.Round(math.Max(0, math.Min(255, float64(pixels.Pix[i+c])+r.Warmth*shift))))
			}
		}
		img = pixels
	}
	return img, nil
}

// Inverse sampling avoids an expanded rotate canvas for very wide photos.
func straighten(img image.Image, degrees float64) (image.Image, error) {
	source := imaging.Clone(img)
	w, h := float64(source.Bounds().Dx()), float64(source.Bounds().Dy())
	angle := degrees * math.Pi / 180
	cos, sin := math.Cos(angle), math.Sin(angle)
	scale := math.Min(w/(w*cos+h*math.Abs(sin)), h/(w*math.Abs(sin)+h*cos))
	cw, ch := int(math.Floor(w*scale))-2, int(math.Floor(h*scale))-2
	if cw < 1 || ch < 1 {
		return nil, errors.New("invalid_recipe")
	}
	result := image.NewNRGBA(image.Rect(0, 0, cw, ch))
	for y := 0; y < ch; y++ {
		for x := 0; x < cw; x++ {
			dx, dy := float64(x)-float64(cw-1)/2, float64(y)-float64(ch-1)/2
			sx, sy := cos*dx+sin*dy+(w-1)/2, -sin*dx+cos*dy+(h-1)/2
			ix, iy := int(math.Floor(sx)), int(math.Floor(sy))
			fx, fy := sx-float64(ix), sy-float64(iy)
			var sum [4]float64
			for _, sample := range []struct {
				x, y   int
				weight float64
			}{
				{ix, iy, (1 - fx) * (1 - fy)}, {ix + 1, iy, fx * (1 - fy)},
				{ix, iy + 1, (1 - fx) * fy}, {ix + 1, iy + 1, fx * fy},
			} {
				pixel := source.NRGBAAt(sample.x, sample.y)
				alpha := float64(pixel.A) * sample.weight
				sum[0] += float64(pixel.R) * alpha
				sum[1] += float64(pixel.G) * alpha
				sum[2] += float64(pixel.B) * alpha
				sum[3] += alpha
			}
			at := result.PixOffset(x, y)
			if sum[3] > 0 {
				for c := 0; c < 3; c++ {
					result.Pix[at+c] = uint8(math.Round(sum[c] / sum[3]))
				}
			}
			result.Pix[at+3] = uint8(math.Round(sum[3]))
		}
	}
	return result, nil
}

func mask(img image.Image, marks []MaskMark) (image.Image, error) {
	w, h := img.Bounds().Dx(), img.Bounds().Dy()
	if len(marks) == 0 || len(marks) > 1000 || w*h > 8000000 {
		return nil, errors.New("invalid_recipe")
	}
	budget := 0.0
	for _, mark := range marks {
		if mark.X < 0 || mark.X > 100 || mark.Y < 0 || mark.Y > 100 || mark.Radius < 0.1 || mark.Radius > 10 {
			return nil, errors.New("invalid_recipe")
		}
		radius := mark.Radius * float64(min(w, h)) / 100
		budget += 4 * math.Pow(radius+1, 2)
	}
	if budget > 200000000 {
		return nil, errors.New("invalid_recipe")
	}
	result := imaging.Clone(img)
	for _, mark := range marks {
		cx, cy := mark.X*float64(w)/100, mark.Y*float64(h)/100
		radius := mark.Radius * float64(min(w, h)) / 100
		for y := max(0, int(math.Floor(cy-radius))); y < min(h, int(math.Ceil(cy+radius))); y++ {
			for x := max(0, int(math.Floor(cx-radius))); x < min(w, int(math.Ceil(cx+radius))); x++ {
				if math.Hypot(float64(x)+0.5-cx, float64(y)+0.5-cy) <= radius {
					alpha := uint8(0)
					if mark.Visible {
						alpha = 255
					}
					result.Pix[result.PixOffset(x, y)+3] = alpha
				}
			}
		}
	}
	return result, nil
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

func verifyImage(source io.ReadSeeker) (Metadata, error) {
	var metadata Metadata
	size, err := source.Seek(0, io.SeekEnd)
	if err != nil || size <= 0 || size > 10*1024*1024 {
		return metadata, errors.New("invalid_image")
	}
	if _, err = source.Seek(0, io.SeekStart); err != nil {
		return metadata, errors.New("invalid_image")
	}
	config, format, err := image.DecodeConfig(io.LimitReader(source, size))
	if err != nil || (format != "png" && format != "jpeg" && format != "gif" && format != "webp") || config.Width <= 0 || config.Height <= 0 || int64(config.Width)*int64(config.Height) > 40000000 {
		return metadata, errors.New("invalid_image")
	}
	if _, err = source.Seek(0, io.SeekStart); err != nil {
		return metadata, errors.New("invalid_image")
	}
	decoded, actual, err := image.Decode(io.LimitReader(source, size))
	if err != nil || actual != format || decoded.Bounds().Dx() <= 0 || decoded.Bounds().Dy() <= 0 || decoded.Bounds().Dx() > config.Width || decoded.Bounds().Dy() > config.Height {
		return metadata, errors.New("invalid_image")
	}
	metadata.Width, metadata.Height, metadata.Format = config.Width, config.Height, format
	return metadata, nil
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "verify-image" {
		metadata, err := verifyImage(os.Stdin)
		if err != nil {
			json.NewEncoder(os.Stdout).Encode(map[string]string{"error": "invalid_image"})
			os.Exit(1)
		}
		if json.NewEncoder(os.Stdout).Encode(metadata) != nil {
			os.Exit(1)
		}
		return
	}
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

// A bounded visual hint; not proof of identical content or a deletion decision.
func comparisonHash(img image.Image) string {
	small := imaging.Resize(img, 9, 9, imaging.Lanczos)
	var gray [9][9]float64
	low, high := 255.0, 0.0
	for y := 0; y < 9; y++ {
		for x := 0; x < 9; x++ {
			r, g, b, a := small.At(x, y).RGBA()
			value := (0.299*float64(r) + 0.587*float64(g) + 0.114*float64(b) + float64(65535-a)) / 257
			gray[y][x] = value
			low = math.Min(low, value)
			high = math.Max(high, value)
		}
	}
	if high-low < 24 {
		return ""
	}
	var hash strings.Builder
	for y := 0; y < 8; y++ {
		for x := 0; x < 8; x++ {
			for _, other := range []float64{gray[y][x+1], gray[y+1][x]} {
				if gray[y][x] > other {
					hash.WriteByte('1')
				} else {
					hash.WriteByte('0')
				}
			}
		}
	}
	return hash.String()
}

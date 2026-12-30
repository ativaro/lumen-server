// The rclone of a server backup: upstream's own main with the two kinds of devices and the commands Lumen calls.
// Everything else of rclone (all other storage services, mounts, its web page, self-update) is left out of the program.
// Own to it: a file appears under its name on a device only once it is there in full.
package main

import (
	"context"
	"errors"
	"fmt"
	"io"

	_ "github.com/rclone/rclone/backend/sftp"
	_ "github.com/rclone/rclone/backend/smb"
	"github.com/rclone/rclone/cmd"
	_ "github.com/rclone/rclone/cmd/about"
	_ "github.com/rclone/rclone/cmd/cat"
	_ "github.com/rclone/rclone/cmd/deletefile"
	_ "github.com/rclone/rclone/cmd/lsf"
	_ "github.com/rclone/rclone/cmd/obscure"
	_ "github.com/rclone/rclone/cmd/rcat"
	_ "github.com/rclone/rclone/cmd/serve/restic"
	_ "github.com/rclone/rclone/cmd/version"
	"github.com/rclone/rclone/fs"
	"github.com/rclone/rclone/fs/config/configmap"
	"github.com/rclone/rclone/lib/random"
)

// Both backends write an upload straight onto its name. A cancel, a restart or a lost line then left half an index
// or snapshot there, and restic reads nothing more from such a repository.
type complete struct{ fs.Fs }

func (f complete) Put(ctx context.Context, in io.Reader, src fs.ObjectInfo, options ...fs.OpenOption) (fs.Object, error) {
	name := src.Remote()
	// restic passes over names that are no IDs: what stays behind here is never read.
	part, err := f.Fs.Put(ctx, in, fs.NewOverrideRemote(src, name+"."+random.String(8)+".partial"), options...)
	if err != nil {
		return nil, err
	}
	// A request that ends early is no error to either backend.
	if src.Size() >= 0 && part.Size() != src.Size() {
		_ = part.Remove(ctx)
		return nil, fmt.Errorf("upload of %s ended early", name)
	}
	move := f.Features().Move
	done, err := move(ctx, part, name)
	if err != nil {
		// A share renames onto no existing name: a repeated upload replaces what the first one left there.
		if old, missing := f.NewObject(ctx, name); missing == nil && old.Remove(ctx) == nil {
			done, err = move(ctx, part, name)
		}
	}
	if err != nil {
		_ = part.Remove(ctx)
		return nil, err
	}
	return done, nil
}

func init() {
	for _, kind := range []string{"sftp", "smb"} {
		info, err := fs.Find(kind)
		if err != nil {
			panic(err)
		}
		open := info.NewFs
		info.NewFs = func(ctx context.Context, name, root string, config configmap.Mapper) (fs.Fs, error) {
			f, err := open(ctx, name, root, config)
			if err != nil && !errors.Is(err, fs.ErrorIsFile) {
				return f, err
			}
			return complete{f}, err
		}
	}
}

func main() {
	cmd.Main()
}

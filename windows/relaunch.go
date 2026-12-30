//go:build windows

// A temporary copy runs outside _internal so Windows can release the old files.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

const exe = "CodexDetective.exe"
const setup = "CodexDetective-Setup-x64.exe"
const portable = "CodexDetective-Windows-x64.zip"

type request struct {
	PID    uint32
	Action string
	Files  map[string]string
}

func verify(stage string, files map[string]string) error {
	count := 0
	err := filepath.WalkDir(stage, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() || path == filepath.Join(stage, "relaunch.exe") {
			return nil
		}
		rel, err := filepath.Rel(stage, path)
		if err != nil {
			return err
		}
		expected := files[filepath.ToSlash(rel)]
		if expected == "" || !d.Type().IsRegular() {
			return errors.New("unexpected file")
		}
		f, err := os.Open(path)
		if err != nil {
			return err
		}
		defer f.Close()
		sum := sha256.New()
		if _, err = io.Copy(sum, f); err != nil {
			return err
		}
		if fmt.Sprintf("%x", sum.Sum(nil)) != expected {
			return errors.New("file changed")
		}
		count++
		return nil
	})
	if err != nil {
		return err
	}
	if count != len(files) || count == 0 {
		return errors.New("missing files")
	}
	return nil
}

// Only the executable and its private runtime are owned by the portable build.
// Leave sync, shortcuts and any user-created files at the root in place.
func replacePortable(root, stage string, check func() error) (err error) {
	backup := filepath.Join(stage, "old")
	if err = os.Mkdir(backup, 0700); err != nil {
		return err
	}
	type move struct{ from, to string }
	var done []move
	defer func() {
		if err == nil {
			return
		}
		for i := len(done) - 1; i >= 0; i-- {
			m := done[i]
			if restore := os.Rename(m.to, m.from); restore != nil {
				err = errors.Join(err, restore)
			}
		}
	}()
	for _, name := range []string{"_internal", exe} {
		live := filepath.Join(root, name)
		for _, m := range []move{{live, filepath.Join(backup, name)}, {filepath.Join(stage, "new", name), live}} {
			if err = os.Rename(m.from, m.to); err != nil {
				return err
			}
			done = append(done, m)
		}
	}
	return check()
}

func install(root, stage string, req request) error {
	if err := verify(stage, req.Files); err != nil {
		return err
	}
	check := func() error {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		cmd := exec.CommandContext(ctx, filepath.Join(root, exe), "--check-package")
		cmd.Dir = root
		return cmd.Run()
	}
	if req.Action == "update.zip" && req.Files[portable] != "" && req.Files["new/"+exe] != "" {
		return replacePortable(root, stage, check)
	}
	if req.Action != "update.save" || req.Files[setup] == "" {
		return errors.New("wrong package")
	}
	cmd := exec.Command(filepath.Join(stage, setup), "/SP-", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
		"/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS", "/DIR="+root)
	cmd.Dir = stage
	if err := cmd.Run(); err != nil {
		return err
	}
	return check()
}

func alert(message string) {
	text, _ := syscall.UTF16PtrFromString(message)
	title, _ := syscall.UTF16PtrFromString("Codex 侦探姬")
	syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(text)), uintptr(unsafe.Pointer(title)), 0x30)
}

func main() {
	var req request
	self, err := os.Executable()
	if err != nil || json.NewDecoder(io.LimitReader(os.Stdin, 4<<20)).Decode(&req) != nil || req.PID != uint32(os.Getppid()) {
		return
	}
	stage := filepath.Dir(self)
	root := filepath.Dir(stage)
	if !strings.HasPrefix(filepath.Base(stage), ".detective-") || filepath.Base(self) != "relaunch.exe" {
		return
	}
	handle, err := syscall.OpenProcess(syscall.SYNCHRONIZE, false, req.PID)
	if err != nil {
		return
	}
	defer syscall.CloseHandle(handle)
	// The owner exits only after the wait handle is open. Never terminate another process.
	if _, err = fmt.Fprintln(os.Stdout, "ready"); err != nil {
		return
	}
	if result, err := syscall.WaitForSingleObject(handle, 120000); err != nil || result != syscall.WAIT_OBJECT_0 {
		alert("侦探姬未能及时退出，更新已停止。")
		return
	}
	err = install(root, stage, req)
	if err == nil {
		os.RemoveAll(filepath.Join(stage, "old"))
	}
	// A failed rollback can leave original files in old. Never remove them on error.
	os.RemoveAll(filepath.Join(stage, "new"))
	os.Remove(filepath.Join(stage, setup))
	os.Remove(filepath.Join(stage, portable))
	cmd := exec.Command(filepath.Join(root, exe))
	cmd.Dir = root
	cmd.Env = append(os.Environ(), "CODEX_DETECTIVE_RELAUNCH="+filepath.Base(stage))
	if err != nil {
		cmd.Env = append(cmd.Env, "CODEX_DETECTIVE_UPDATE_FAILED=1")
	}
	if cmd.Start() != nil {
		alert("无法重新打开侦探姬，请检查程序目录和文件权限。")
	}
}

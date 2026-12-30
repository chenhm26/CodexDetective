//go:build windows

package main

import (
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func fixture(t *testing.T) (string, string) {
	t.Helper()
	root := t.TempDir()
	stage := filepath.Join(root, ".detective-12345678")
	for name, value := range map[string]string{
		"CodexDetective.exe": "old", "_internal/version": "1", "sync/user": "keep", "other.txt": "mine",
		".detective-12345678/new/CodexDetective.exe": "new", ".detective-12345678/new/_internal/version": "2",
	} {
		path := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
	}
	return root, stage
}

func checkFile(t *testing.T, root, name, want string) {
	t.Helper()
	got, err := os.ReadFile(filepath.Join(root, name))
	if err != nil || string(got) != want {
		t.Fatalf("%s = %q %v", name, got, err)
	}
}

func TestPortableRollback(t *testing.T) {
	for _, fail := range []bool{false, true} {
		root, stage := fixture(t)
		err := replacePortable(root, stage, func() error {
			checkFile(t, root, "CodexDetective.exe", "new")
			if fail {
				return fmt.Errorf("self-check failed")
			}
			return nil
		})
		if (err != nil) != fail {
			t.Fatal(err)
		}
		if fail {
			checkFile(t, root, "CodexDetective.exe", "old")
			checkFile(t, root, "_internal/version", "1")
		} else {
			checkFile(t, root, "_internal/version", "2")
		}
		checkFile(t, root, "sync/user", "keep")
		checkFile(t, root, "other.txt", "mine")
	}
}

func TestIncompleteSwapRestoresOldFiles(t *testing.T) {
	root, stage := fixture(t)
	if err := os.Remove(filepath.Join(stage, "new", "CodexDetective.exe")); err != nil {
		t.Fatal(err)
	}
	if replacePortable(root, stage, func() error { return nil }) == nil {
		t.Fatal("accepted incomplete update")
	}
	checkFile(t, root, "CodexDetective.exe", "old")
	checkFile(t, root, "_internal/version", "1")
}

func TestValidatesAllFilesAgainAfterExit(t *testing.T) {
	_, stage := fixture(t)
	files := map[string]string{"new/CodexDetective.exe": fmt.Sprintf("%x", sha256.Sum256([]byte("new"))), "new/_internal/version": fmt.Sprintf("%x", sha256.Sum256([]byte("2")))}
	if err := verify(stage, files); err != nil {
		t.Fatal(err)
	}
	files["new/_internal/version"] = "bad"
	if verify(stage, files) == nil {
		t.Fatal("changed update accepted")
	}
	delete(files, "new/_internal/version")
	if verify(stage, files) == nil {
		t.Fatal("extra file accepted")
	}
}

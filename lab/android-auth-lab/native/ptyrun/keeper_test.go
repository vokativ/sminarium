package main

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

// A keeper whose subreaper setup is refused must not start the command: an orphan that dropped its marker would then leave the task's tree.
func TestRefusedSubreaperNeverStartsTheCommand(t *testing.T) {
	if syscall.Getpgrp() == os.Getpid() {
		t.Skip("setsid needs a process that is not a group leader")
	}
	dir := t.TempDir()
	marker := filepath.Join(dir, "started")
	was := becomeSubreaper
	becomeSubreaper = func() error { return errors.New("refused") }
	defer func() { becomeSubreaper = was }()
	status := runKeeper([]string{"/bin/sh", "-c", "touch " + marker}, "")
	if status != 127 {
		t.Fatalf("status %d, want 127", status)
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("the command ran although the subreaper was refused")
	}
}

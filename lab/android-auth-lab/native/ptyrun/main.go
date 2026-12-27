// ptyrun runs a command on a fresh pseudo-terminal so interactive login TUIs
// (Antigravity, Claude setup-token, Pi /login) work under an Android app that
// only has pipes. Stdin bytes are written to the terminal; terminal output is
// copied to stdout. The exit status is the child's.
//
// With -setsid it is instead the session launcher (backlog §9): it starts a new session, so the harness leads
// its own process group and the app can signal the whole group, then execs the command in place (same PID,
// same environment, no terminal).
//
// With -setsid -keep it is the keeper of one task (docs/ACP.md §9.6, 27 November 2026): it starts a new session,
// becomes a child subreaper (PR_SET_CHILD_SUBREAPER), starts the command as its child in a session of its own, and
// stays. A process of the task whose parent exits is re-parented to the keeper, not to init, so everything the task
// ever started stays below one pid and the app can stop exactly that tree (ProcessSupervisor.stopTask) and no
// other. The keeper reaps every child, closes its three standard streams when the command itself has exited (the
// reader of its stdout sees the end at once), and exits, with the command's exit status, as soon as it has no child
// left. It exits by itself; the app never kills it.
//
// Usage: ptyrun [-cols N] [-rows N] -- command [args...]
// or:    ptyrun -setsid [-keep] -- /absolute/command [args...]
package main

import (
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"unsafe"
)

func ioctl(fd, request, arg uintptr) error {
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, fd, request, arg); errno != 0 {
		return errno
	}
	return nil
}

func openPTY(cols, rows uint16) (master, slave *os.File, err error) {
	master, err = os.OpenFile("/dev/ptmx", os.O_RDWR|syscall.O_NOCTTY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, nil, err
	}
	var unlock int32
	if err = ioctl(master.Fd(), syscall.TIOCSPTLCK, uintptr(unsafe.Pointer(&unlock))); err != nil {
		master.Close()
		return nil, nil, fmt.Errorf("unlockpt: %w", err)
	}
	var number uint32
	if err = ioctl(master.Fd(), syscall.TIOCGPTN, uintptr(unsafe.Pointer(&number))); err != nil {
		master.Close()
		return nil, nil, fmt.Errorf("ptsname: %w", err)
	}
	slave, err = os.OpenFile(fmt.Sprintf("/dev/pts/%d", number), os.O_RDWR|syscall.O_NOCTTY|syscall.O_CLOEXEC, 0)
	if err != nil {
		master.Close()
		return nil, nil, err
	}
	size := [4]uint16{rows, cols, 0, 0}
	if err = ioctl(slave.Fd(), syscall.TIOCSWINSZ, uintptr(unsafe.Pointer(&size))); err != nil {
		master.Close()
		slave.Close()
		return nil, nil, fmt.Errorf("winsize: %w", err)
	}
	return master, slave, nil
}

// commandEnv is this process's environment with PHONEAGENT_LD_PRELOAD turned back into LD_PRELOAD. The app's preload
// shims need Bionic's libc, which this Go program does not link, so the linker refuses to start ptyrun with them in
// LD_PRELOAD; the app passes them under the other name, and they apply from the command on.
func commandEnv() []string {
	preload, ok := os.LookupEnv("PHONEAGENT_LD_PRELOAD")
	if !ok {
		return os.Environ()
	}
	var env []string
	for _, entry := range os.Environ() {
		if !strings.HasPrefix(entry, "PHONEAGENT_LD_PRELOAD=") && !strings.HasPrefix(entry, "LD_PRELOAD=") {
			env = append(env, entry)
		}
	}
	return append(env, "LD_PRELOAD="+preload)
}

func main() {
	// Wide default so long OAuth URLs are not wrapped across lines.
	cols := flag.Uint("cols", 1000, "terminal columns")
	rows := flag.Uint("rows", 50, "terminal rows")
	setsid := flag.Bool("setsid", false, "start a new session and exec the command in place, without a terminal")
	statusPath := flag.String("status", "", "with -keep: the file the keeper writes (\"done <status>\") when it leaves by its own rule, so the app can tell that from a keeper that was killed")
	keep := flag.Bool("keep", false, "with -setsid: stay as the command's parent and subreaper instead of becoming it (one task's keeper)")
	flag.Parse()
	if flag.NArg() == 0 {
		fmt.Fprintln(os.Stderr, "usage: ptyrun [-cols N] [-rows N] -- command [args...] | ptyrun -setsid [-keep] -- /absolute/command [args...]")
		os.Exit(2)
	}
	if *keep && !*setsid {
		fmt.Fprintln(os.Stderr, "ptyrun: -keep needs -setsid")
		os.Exit(2)
	}
	if *setsid && *keep {
		os.Exit(runKeeper(flag.Args(), *statusPath))
	}
	if *setsid {
		if _, err := syscall.Setsid(); err != nil {
			fmt.Fprintln(os.Stderr, "ptyrun: setsid:", err)
			os.Exit(127)
		}
		err := syscall.Exec(flag.Arg(0), flag.Args(), commandEnv())
		fmt.Fprintln(os.Stderr, "ptyrun: exec:", err)
		os.Exit(127)
	}
	master, slave, err := openPTY(uint16(*cols), uint16(*rows))
	if err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun:", err)
		os.Exit(127)
	}
	cmd := exec.Command(flag.Arg(0), flag.Args()[1:]...)
	cmd.Env = commandEnv()
	cmd.Stdin, cmd.Stdout, cmd.Stderr = slave, slave, slave
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true, Setctty: true, Ctty: 0}
	if err := cmd.Start(); err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun:", err)
		os.Exit(127)
	}
	slave.Close()
	// The child leads its own session, so a signal to ptyrun alone would orphan it: pass termination
	// signals on to the child's whole process group. (SIGKILL cannot be caught; the app stops the tree.)
	signals := make(chan os.Signal, 4)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGHUP, syscall.SIGINT)
	go func() {
		for s := range signals {
			syscall.Kill(-cmd.Process.Pid, s.(syscall.Signal))
		}
	}()
	go io.Copy(master, os.Stdin)
	// Reading the master ends with EIO once the child and its descendants close the terminal.
	io.Copy(os.Stdout, master)
	err = cmd.Wait()
	if exit, ok := err.(*exec.ExitError); ok {
		if status, ok := exit.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			os.Exit(128 + int(status.Signal()))
		}
		os.Exit(exit.ExitCode())
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun:", err)
		os.Exit(127)
	}
}

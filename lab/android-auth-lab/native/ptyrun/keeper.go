package main

import (
	"fmt"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
	"unsafe"
)

// prSetChildSubreaper is PR_SET_CHILD_SUBREAPER of <linux/prctl.h> (Linux 3.4). The flag is the calling process's, survives
// execve and is not inherited by a fork, so only the keeper has it and a task's own processes are never subreapers.
const prSetChildSubreaper = 36

// becomeSubreaper makes this process a child subreaper. A variable so the test can refuse it.
var becomeSubreaper = func() error {
	if _, _, errno := syscall.RawSyscall(syscall.SYS_PRCTL, prSetChildSubreaper, 1, 0); errno != 0 {
		return errno
	}
	return nil
}

// keeperState is what the signal forwarder and the reaping loop share: the command's pid, and whether it has been reaped (its pid
// may then belong to someone else, so nothing is signalled to it).
type keeperState struct {
	mutex sync.Mutex
	child int
	gone  bool
}

// forward sends sig to the command's process group, unless the command has been reaped.
func (k *keeperState) forward(sig syscall.Signal) {
	k.mutex.Lock()
	defer k.mutex.Unlock()
	if !k.gone {
		syscall.Kill(-k.child, sig)
	}
}

func (k *keeperState) reaped() {
	k.mutex.Lock()
	k.gone = true
	k.mutex.Unlock()
}

// exitStatus is the shell's convention for the status the command left: its exit code, or 128 plus the signal that ended it.
func exitStatus(ws syscall.WaitStatus) int {
	if ws.Signaled() {
		return 128 + int(ws.Signal())
	}
	return ws.ExitStatus()
}

// runKeeper is `ptyrun -setsid -keep -- command...`. It returns the exit status of the process.
//
//   - It leads a session of its own (the app never signals its group) and becomes a child subreaper.
//   - The command runs as its child, in a session and process group of its own (as the exec-in-place launcher left it), with the
//     keeper's own standard streams and environment.
//   - Every child is reaped, the command's and every orphan that was re-parented to the keeper. While the command lives its
//     termination signals are passed on to its process group.
//   - When the command has exited the keeper closes its own copies of the three standard streams, so the app's reader of the
//     command's stdout sees the end of the stream even while orphans of the task are still running.
//   - With no child left the keeper exits with the command's status. A subreaper whose prctl is refused never starts the command (status 127):
//     without it an orphan that dropped its marker would leave the task's tree and the app could not stop it.
//
// markDone writes "done <status>" to the status file, if there is one, and returns status. The app confirms a stop by this file alone.
func markDone(path string, status int) int {
	if path != "" {
		os.WriteFile(path, []byte(fmt.Sprintf("done %d\n", status)), 0600)
	}
	return status
}

func runKeeper(argv []string, statusPath string) int {
	if _, err := syscall.Setsid(); err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun: setsid:", err)
		return markDone(statusPath, 127) // nothing was started: a known result, the app may release the task
	}
	if err := becomeSubreaper(); err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun: subreaper:", err)
		return markDone(statusPath, 127) // nothing was started: a known result, the app may release the task
	}
	// The command writes into pipes of the keeper's, which it relays to its own stdout and stderr: a tool that keeps the command's pipe open holds the
	// keeper's pipe, not the app's, so the app's reader sees the end when the command is gone.
	outR, outW, err1 := os.Pipe()
	errR, errW, err2 := os.Pipe()
	if err1 != nil || err2 != nil {
		fmt.Fprintln(os.Stderr, "ptyrun: pipe")
		return markDone(statusPath, 127) // nothing was started: a known result, the app may release the task
	}
	// A closed consumer is not the keeper's death (a write to a broken pipe on fd 1 or 2 would kill a Go program with SIGPIPE) and not the command's:
	// the relay goes on draining into nothing, so the command never blocks on a full pipe and the keeper keeps reaping.
	signal.Ignore(syscall.SIGPIPE)
	relays := []*relayState{{src: outR, dst: os.Stdout, fd: 1}, {src: errR, dst: os.Stderr, fd: 2}}
	for _, r := range relays {
		go r.run()
	}
	attr := &syscall.ProcAttr{Env: commandEnv(), Files: []uintptr{0, outW.Fd(), errW.Fd()}, Sys: &syscall.SysProcAttr{Setsid: true}}
	child, err := syscall.ForkExec(argv[0], argv, attr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun: exec:", err)
		return markDone(statusPath, 127) // nothing was started: a known result, the app may release the task
	}
	outW.Close()
	errW.Close()
	state := &keeperState{child: child}
	signals := make(chan os.Signal, 4)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGHUP, syscall.SIGINT)
	go func() {
		for s := range signals {
			state.forward(s.(syscall.Signal))
		}
	}()
	status := 127
	var drained chan struct{}
	for {
		var ws syscall.WaitStatus
		pid, err := syscall.Wait4(-1, &ws, 0, nil)
		if err == syscall.EINTR {
			continue
		}
		if err == syscall.ECHILD { // the kernel says nothing of the task is left: the only proof the task is gone
			markDone(statusPath, status) // proof first, before any stream is waited for: the task is gone whatever a reader is still doing
			if drained != nil {
				<-drained
			}
			return status
		}
		if err != nil { // any other failure proves nothing
			fmt.Fprintln(os.Stderr, "ptyrun: wait4:", err)
			return status
		}
		if pid == child {
			state.reaped()
			status = exitStatus(ws)
			if statusPath != "" { // the command's own exit status, for the app, before any stream is drained: a stalled reader cannot hide it ("done" below is the proof of containment)
				os.WriteFile(statusPath, []byte(fmt.Sprintf("exit %d\n", status)), 0600)
			}
			// What the command wrote is relayed in full before the streams close, however late the app's reader is, in a goroutine of its own so that
			// reaping never waits for a reader. A tool that holds the command's pipe open is not waited for, and a stream that does not empty within
			// drainLimit is closed as it is (a reader that stalls is the app's transport failure, not a clean end).
			drained = make(chan struct{})
			// Each stream is drained and closed on its own: a tool that keeps writing to stderr cannot hold up the end of stdout, which the app reads for adapter exit.
			syscall.Close(0)
			var wg sync.WaitGroup
			for _, r := range relays {
				wg.Add(1)
				go func(r *relayState) {
					defer wg.Done()
					// stdout is called drained only by a ".drained" mark written before the close; no mark (a cut, or a write that failed) means cut: it fails closed.
					if r.drain(drainLimit, drainStall) && r.fd == 1 && statusPath != "" {
						os.WriteFile(statusPath+".drained", []byte("drained\n"), 0600)
					}
					syscall.Close(r.fd)
				}(r)
			}
			go func() {
				wg.Wait()
				close(drained)
			}()
		}
	}
}

// drainLimit is the longest the keeper waits for its streams to empty after the command has exited.
const drainLimit = 60 * time.Second

// drainStall is how long a stream may make no progress (the consumer reads nothing) before it is closed as it is: a reader that stalls is the app's transport failure.
const drainStall = 10 * time.Second

// relayState copies one of the command's pipes to one of the keeper's own streams.
type relayState struct {
	src, dst *os.File
	fd       int          // the keeper's own descriptor that dst is, closed when this stream is drained
	written  atomic.Int64 // bytes the consumer has taken: the progress of this stream
	writing  atomic.Int32 // a copy of bytes that were read is under way
	dead     atomic.Bool  // the consumer is gone: what comes is discarded
}

func (r *relayState) run() {
	buf := make([]byte, 4*1024) // small, so one write is short enough for a stall to mean what it says
	for {
		n, err := r.src.Read(buf)
		if n > 0 {
			r.writing.Add(1)
			if !r.dead.Load() {
				if w, werr := r.dst.Write(buf[:n]); werr != nil {
					r.dead.Store(true)
				} else {
					r.written.Add(int64(w))
				}
			}
			r.writing.Add(-1)
		}
		if err != nil {
			return
		}
	}
}

// pending is the number of bytes in the pipe that nobody has read yet.
func (r *relayState) pending() int {
	var n int32
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, r.src.Fd(), syscall.TIOCINQ, uintptr(unsafe.Pointer(&n))); errno != 0 {
		return 0
	}
	return int(n)
}

// drain returns once the pipe has been empty and no write has been under way on two looks 10 ms apart (the second look catches bytes the copier took out of
// the pipe a moment before it began to write them).
// drain reports whether the stream emptied (true) or was cut by the stall or the total limit (false).
func (r *relayState) drain(limit, stall time.Duration) bool {
	stable := 0
	until := time.Now().Add(limit)
	progress, wrote, last := r.pending(), r.written.Load(), time.Now()
	for stable < 2 && time.Now().Before(until) {
		time.Sleep(10 * time.Millisecond)
		if p, w := r.pending(), r.written.Load(); p < progress || w != wrote || r.writing.Load() == 0 && p == 0 {
			progress, wrote, last = p, w, time.Now() // the consumer took bytes, or nothing is waiting
		} else if time.Since(last) > stall {
			return false
		}
		if r.pending() == 0 && (r.writing.Load() == 0) {
			stable++
		} else {
			stable = 0
		}
	}
	return stable >= 2
}

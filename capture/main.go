// Native CLI helper for Windows and macOS.
// The app talks directly to the packaged Codex over the inherited stdin/stdout.
// Only selected diagnostic messages on the child process's stderr are inspected.
package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"
)

const maxLine = 4 << 20
const rustLog = "warn,tungstenite::protocol=trace,tungstenite::protocol::frame=off,codex_api::sse::responses=trace"

var modelName = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,199}$")
var responseID = regexp.MustCompile("^[A-Za-z0-9_-]{1,256}$")

type metadata struct {
	Key      string `json:"sha256"`
	Protocol string `json:"protocol"`
	Body     string `json:"model,omitempty"`
	Header   string `json:"header,omitempty"`
}

type diagnosticLine struct {
	Level  string
	Target string
	Fields struct{ Message string }
}

type streamEvent struct {
	Type     string
	Headers  map[string]any
	Response struct {
		ID      string
		Model   string
		Headers map[string]any
	}
}

func modelHeader(headers map[string]any) string {
	for k, v := range headers {
		if !strings.EqualFold(k, "openai-model") && !strings.EqualFold(k, "x-openai-model") {
			continue
		}
		if list, ok := v.([]any); ok && len(list) > 0 {
			v = list[0]
		}
		if s, ok := v.(string); ok && modelName.MatchString(s) {
			return s
		}
	}
	return ""
}

func extract(d diagnosticLine) (metadata, bool) {
	var prefix, protocol string
	switch d.Target {
	case "tungstenite::protocol":
		prefix, protocol = "Received message ", "WS"
	case "codex_api::sse::responses":
		prefix, protocol = "SSE event: ", "SSE"
	default:
		return metadata{}, false
	}
	if d.Level != "TRACE" || !strings.HasPrefix(d.Fields.Message, prefix) {
		return metadata{}, false
	}
	var event streamEvent
	if json.Unmarshal([]byte(d.Fields.Message[len(prefix):]), &event) != nil ||
		(event.Type != "response.created" && event.Type != "response.completed" && event.Type != "response.incomplete") ||
		!responseID.MatchString(event.Response.ID) {
		return metadata{}, false
	}
	rec := metadata{Key: fmt.Sprintf("%x", sha256.Sum256([]byte(event.Response.ID))), Protocol: protocol}
	if modelName.MatchString(event.Response.Model) {
		rec.Body = event.Response.Model
	}
	rec.Header = modelHeader(event.Response.Headers)
	if rec.Header == "" {
		rec.Header = modelHeader(event.Headers)
	}
	return rec, true
}

func filter(input io.Reader, out, diagnostics io.Writer) error {
	source := bufio.NewReaderSize(input, maxLine)
	encoder := json.NewEncoder(out)
	skipping := false
	var writeError error
	for {
		line, err := source.ReadSlice('\n')
		if err == bufio.ErrBufferFull {
			skipping = true
			continue
		}
		if err == io.EOF {
			return writeError
		}
		if err != nil {
			return err
		}
		if skipping {
			skipping = false
			continue
		}
		// Skip token deltas and other high-volume traces before decoding JSON.
		if bytes.Contains(line, []byte(`"level":"TRACE"`)) &&
			!bytes.Contains(line, []byte("response.created")) &&
			!bytes.Contains(line, []byte("response.completed")) &&
			!bytes.Contains(line, []byte("response.incomplete")) {
			continue
		}
		var d diagnosticLine
		if json.Unmarshal(line, &d) != nil {
			// Preserve startup errors, but do not forward unstructured trace data.
			if !bytes.Contains(line, []byte("TRACE")) {
				_, _ = diagnostics.Write(line)
			}
			continue
		}
		if d.Level == "ERROR" || d.Level == "WARN" {
			_, _ = diagnostics.Write(line)
			continue
		}
		if record, ok := extract(d); ok && writeError == nil {
			// Keep draining stderr even if the disk fills up.
			writeError = encoder.Encode(record)
			if writeError != nil {
				fmt.Fprintln(diagnostics, "Codex Speed: cannot write response metadata")
			}
		}
	}
}

func isAppServer(args []string) bool {
	for len(args) > 1 && (args[0] == "-c" || args[0] == "--config") {
		args = args[2:]
	}
	if len(args) == 0 || args[0] != "app-server" {
		return false
	}
	for _, arg := range args[1:] {
		switch arg {
		case "daemon", "proxy", "generate-ts", "generate-json-schema", "--startup-oauth", "--print-startup-config", "--help":
			return false
		}
	}
	return true
}

func observe(cmd *exec.Cmd, dir string) error {
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	base := filepath.Join(dir, fmt.Sprintf("%d-%d", time.Now().UnixMilli(), os.Getpid()))
	output, err := os.OpenFile(base+".jsonl", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	defer output.Close()
	cmd.Env = append(cmd.Env, "LOG_FORMAT=json", "RUST_LOG="+rustLog)
	pipe, err := cmd.StderrPipe()
	if err != nil {
		return err
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	marker := base + ".active"
	if err = os.WriteFile(marker, nil, 0600); err == nil {
		defer os.Remove(marker)
		stop := make(chan struct{})
		defer close(stop)
		go func() {
			ticker := time.NewTicker(5 * time.Second)
			defer ticker.Stop()
			for {
				select {
				case now := <-ticker.C:
					if os.Chtimes(marker, now, now) != nil {
						return
					}
				case <-stop:
					return
				}
			}
		}()
	}
	if err = filter(pipe, output, os.Stderr); err != nil {
		fmt.Fprintln(os.Stderr, "Codex Speed: metadata capture stopped:", err)
	}
	return cmd.Wait()
}

func validCLIName(system, name string) bool {
	if system == "darwin" {
		return name == "codex"
	}
	return system == "windows" && strings.EqualFold(name, "codex.exe")
}

func run() error {
	binary := os.Getenv("CODEX_SPEED_CLI")
	dir := os.Getenv("CODEX_SPEED_STORE")
	if !filepath.IsAbs(binary) || !validCLIName(runtime.GOOS, filepath.Base(binary)) || !filepath.IsAbs(dir) {
		return fmt.Errorf("use the Codex Speed launcher")
	}
	os.Unsetenv("CODEX_SPEED_CLI")
	os.Unsetenv("CODEX_SPEED_STORE")
	os.Unsetenv("CODEX_CLI_PATH")
	// Child tools must resolve the bundled CLI, never re-enter this launcher.
	os.Setenv("CODEX_APP_RUNTIME_CLI_PATH", binary)
	cmd := exec.Command(binary, os.Args[1:]...)
	cmd.Stdin, cmd.Stdout = os.Stdin, os.Stdout
	cmd.Env = os.Environ()
	if isAppServer(os.Args[1:]) {
		return observe(cmd, dir)
	}
	cmd.Stderr = os.Stderr
	return cmd.Run()
}

func main() {
	if err := run(); err != nil {
		if exit, ok := err.(*exec.ExitError); ok {
			os.Exit(exit.ExitCode())
		}
		fmt.Fprintln(os.Stderr, "Codex Speed:", err)
		os.Exit(1)
	}
}

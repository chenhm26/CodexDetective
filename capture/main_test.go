package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"strings"
	"testing"
)

func diagnostic(target, message string) string {
	data, _ := json.Marshal(map[string]any{
		"level": "TRACE", "target": target,
		"fields": map[string]any{"message": message},
	})
	return string(data) + "\n"
}

func TestOnlyResponseMetadataIsKept(t *testing.T) {
	payload := "{\"type\":\"response.completed\",\"response\":{\"id\":\"resp_123\",\"model\":\"server-a\",\"headers\":{\"openai-model\":\"header-b\"},\"output\":[{\"text\":\"PRIVATE\"}]}}"
	for _, item := range []struct{ target, prefix, protocol string }{
		{"tungstenite::protocol", "Received message ", "WS"},
		{"codex_api::sse::responses", "SSE event: ", "SSE"},
	} {
		var out, stderr bytes.Buffer
		input := diagnostic(item.target, item.prefix+payload)
		if err := filter(strings.NewReader(input), &out, &stderr); err != nil {
			t.Fatal(err)
		}
		var report metadata
		if err := json.Unmarshal(out.Bytes(), &report); err != nil {
			t.Fatal(err)
		}
		if report.Key != fmt.Sprintf("%x", sha256.Sum256([]byte("resp_123"))) ||
			report.Body != "server-a" || report.Header != "header-b" || report.Protocol != item.protocol {
			t.Fatal(report)
		}
		if stderr.Len() != 0 || strings.Contains(out.String(), "PRIVATE") || strings.Contains(out.String(), "resp_123") {
			t.Fatal("raw response leaked")
		}
	}
}

func TestUnrelatedLogsAndTextCannotInjectReports(t *testing.T) {
	event := "{\"type\":\"response.completed\",\"response\":{\"id\":\"resp_12\",\"model\":\"forged\"}}"
	input := diagnostic("codex_tools", "Received message "+event) +
		diagnostic("tungstenite::protocol", "Sending frame: "+event) +
		diagnostic("tungstenite::protocol", "Received message {\"type\":\"response.output_text.delta\",\"delta\":"+event+"}") +
		diagnostic("tungstenite::protocol", "Received message {\"type\":\"response.created\",\"response\":{\"id\":\"resp_private\",\"model\":\"arbitrary text here\"}}") +
		diagnostic("tungstenite::protocol", "Received message broken")
	var out, stderr bytes.Buffer
	if err := filter(strings.NewReader(input), &out, &stderr); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out.String(), "forged") || strings.Contains(out.String(), "arbitrary") || stderr.Len() != 0 {
		t.Fatalf("unexpected content %s %s", out.String(), stderr.String())
	}
}

func TestFilterSurvivesOversizedRecord(t *testing.T) {
	input := strings.Repeat("x", maxLine+2) + "\n" + diagnostic("tungstenite::protocol", "Received message "+
		"{\"type\":\"response.created\",\"response\":{\"id\":\"resp_1\",\"model\":\"actual\"}}")
	var out, stderr bytes.Buffer
	if err := filter(strings.NewReader(input), &out, &stderr); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "actual") || stderr.Len() != 0 {
		t.Fatal("reader did not recover")
	}
}

func TestDiagnosticsDoNotRunOnOtherCodexCommands(t *testing.T) {
	if !isAppServer([]string{"-c", "features.code_mode_host=true", "app-server", "--analytics-default-enabled"}) ||
		isAppServer([]string{"exec", "app-server"}) || isAppServer([]string{"app-server", "daemon", "version"}) ||
		isAppServer([]string{"app-server", "--startup-oauth"}) {
		t.Fatal("wrong invocation")
	}
}

func TestRemoteExecutionDoesNotEnableDiagnostics(t *testing.T) {
	if isAppServer([]string{"exec-server", "--concurrent-requests", "--remote", "--environment-id", "demo"}) {
		t.Fatal("remote execution must pass through without capture")
	}
}

func TestBundledCLINameMatchesPlatform(t *testing.T) {
	for _, test := range []struct {
		os, name string
		valid    bool
	}{
		{"windows", "codex.exe", true}, {"windows", "codex", false},
		{"darwin", "codex", true}, {"darwin", "other", false}, {"darwin", "codex.exe", false},
	} {
		if validCLIName(test.os, test.name) != test.valid {
			t.Errorf("%s: unexpected result for %s", test.os, test.name)
		}
	}
}
